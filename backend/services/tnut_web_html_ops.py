from __future__ import annotations

import argparse
import os
import hashlib
import json
import sys
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import sqlalchemy as sa

from services.tnut_web_audit_ops import (DEFAULT_OUTPUT, atomic_json, exclusive_lock,
                                        load_state, rotating_batch, utc_now, append_log)
from services.tnut_web_discovery import crawl
from services.tnut_web_ingest import Article, Attachment, inspect_article, extract_html_preview
from services.tnut_web_review_queue import connect, upsert_case, resolve_if_unchanged, case_counts
from services.tnut_html_snapshot import store_snapshot
from services.tnut_web_sync import Candidate


@dataclass(frozen=True)
class HtmlCandidate:
    source: str
    url: str
    title: str


def html_preview_candidates(source: str, *, max_pages: int, max_articles: int,
                            crawler=crawl, rotate: bool = False) -> tuple[list[Candidate], int, int]:
    """Read HTML navigation only; choose pages without recognized file attachments."""
    if os.getenv('TNUT_WEB_USE_CATALOG') == '1' and crawler is crawl:
        from services.tnut_web_coverage import catalog_candidates
        results = catalog_candidates(source, max_articles, 'html', rotate=rotate)
        if not results.articles:
            # Bootstrap/fallback when catalog has not found HTML-only pages yet.
            results = crawler(source, max_pages=max_pages, max_articles=max_articles)
    else:
        results = crawler(source, max_pages=max_pages, max_articles=max_articles)
    out: list[Candidate] = []
    for article in results.articles:
        if article.attachments or article.possible_attachments:
            continue
        stub = Article(source, article.url, article.title, article.main_text_chars, ())
        attachment = Attachment(1, "HTML", article.url, "HTML: " + article.title[:110])
        out.append(Candidate(stub, attachment))
    if results.errors:
        print(f'HTML_DISCOVERY_WARN [{source}] errors={len(results.errors)}')
    return out, results.pages_fetched, len(results.errors)


def classify_html(article: Article, text: str, *, session_factory=None) -> dict:
    """Compare exact canonical text bytes against *stored* HTML snapshots.

    Existing URL documents with inaccessible snapshots fail closed; we do not
    treat them as new and accidentally create a second version 1.
    """
    from db_session import SessionLocal
    from models.entities import Document
    from services.tnut_web_ingest import BASE_DIR, STORAGE_DIR, sha256_file

    session_factory = session_factory or SessionLocal
    digest = hashlib.sha256(text.encode('utf-8')).hexdigest()
    with session_factory() as db:
        rows = db.scalars(sa.select(Document).where(
            Document.source_type.in_(('text', 'url')), Document.source_url == article.url
        ).order_by(Document.version_no.desc(), Document.created_at.desc()).limit(3)).all()
    if not rows:
        return {'status': 'new_unregistered', 'sha256': digest}
    if len(rows) > 1 and rows[0].replaces_document_id != rows[1].id:
        return {'status': 'changed_requires_review', 'sha256': digest}
    row = rows[0]
    if row.source_type != 'text' or not row.storage_path:
        return {'status': 'changed_requires_review', 'sha256': digest}
    path = (BASE_DIR / row.storage_path).resolve()
    if not path.is_relative_to(STORAGE_DIR.resolve()) or not path.is_file() or path.suffix.lower() != '.txt':
        return {'status': 'changed_requires_review', 'sha256': digest}
    return {'status': 'unchanged' if sha256_file(path) == digest else 'changed_requires_review',
            'sha256': digest, 'document_id': str(row.id)}


def audit_html_case(candidate: Candidate, *, inspector=inspect_article,
                    extractor=extract_html_preview, classifier=classify_html) -> dict:
    """Re-fetch and revalidate page after discovery and before storing evidence."""
    stub = candidate.article
    article, html = inspector(stub.source, stub.url)
    if article.attachments:
        raise ValueError('Article now has supported attachments; use binary audit')
    text = extractor(html)
    if not 120 <= len(text) <= 400_000:
        raise ValueError('HTML text outside safe bounds')
    decision = classifier(article, text)
    return {**decision, 'html_bytes': text.encode('utf-8'), 'article': article, 'attachment': Attachment(
        1, 'HTML', article.url, 'HTML: ' + article.title[:110])}


def build_parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source', choices=('both', 'main', 'admission'), default='both')
    p.add_argument('--max-pages', type=int, default=12)
    p.add_argument('--max-articles', type=int, default=8)
    p.add_argument('--max-html-per-source', type=int, default=2)
    p.add_argument('--output-dir', type=Path, default=DEFAULT_OUTPUT)
    p.add_argument('--audit', action='store_true', help='Compare text digest and write local Review Inbox')
    return p


def run(argv=None, *, discover=html_preview_candidates, auditor=audit_html_case,
        sleeper=time.sleep) -> int:
    p = build_parser()
    args = p.parse_args(argv)
    if not (1 <= args.max_pages <= 20 and 1 <= args.max_articles <= 20 and
            1 <= args.max_html_per_source <= 4):
        p.error('Limits: pages/articles 1..20; html-per-source 1..4')
    out_dir = args.output_dir.expanduser().resolve()
    sources = ('admission', 'main') if args.source == 'both' else (args.source,)
    summaries, errors = [], 0
    try:
        with exclusive_lock(out_dir / '.html_audit.lock'):
            path = out_dir / 'html_rotation_state.json'
            cursors = load_state(path) if args.audit else {}
            for source in sources:
                source_errors, new, repeated, resolved = 0, 0, 0, 0
                if discover is html_preview_candidates:
                    candidates, pages, crawl_errors = discover(
                        source, max_pages=args.max_pages, max_articles=args.max_articles,
                        rotate=args.audit)
                else:
                    candidates, pages, crawl_errors = discover(
                        source, max_pages=args.max_pages, max_articles=args.max_articles)
                source_errors += crawl_errors
                key = f'html|{source}|{args.max_pages}|{args.max_articles}'
                if args.audit:
                    selected, state = rotating_batch(candidates, args.max_html_per_source, cursors.get(key))
                else:
                    selected, state = [], None
                outcomes = Counter()
                for i, candidate in enumerate(selected):
                    if i:
                        sleeper(1)
                    try:
                        decision = auditor(candidate)
                        status = decision['status']
                        if status not in ('new_unregistered', 'unchanged', 'changed_requires_review'):
                            raise ValueError('Unsupported HTML audit classification')
                        with connect(out_dir / 'review_inbox.sqlite3') as db:
                            if status == 'unchanged':
                                resolved += resolve_if_unchanged(db, article=decision['article'],
                                     attachment=decision['attachment'], audit=decision)
                            else:
                                case_id, created = upsert_case(db, article=decision['article'],
                                     attachment=decision['attachment'], audit=decision)
                                if 'html_bytes' in decision:
                                    store_snapshot(db, case_id, decision['html_bytes'])
                                if created:
                                    new += 1
                                else:
                                    repeated += 1
                        outcomes[status] += 1
                        print(f'HTML_AUDIT [{source}] {status} digest={decision["sha256"][:16]}...')
                    except Exception as exc:
                        source_errors += 1
                        print(f'HTML_AUDIT_ERROR [{source}] {type(exc).__name__} (no import performed)')
                if args.audit and selected:
                    cursors[key] = state
                    atomic_json(path, {'schema': 1, 'scopes': cursors})
                summary = {'source': source, 'pages': pages, 'candidates': len(candidates),
                           'attempted': len(selected), 'outcomes': dict(outcomes),
                           'new_cases': new, 'repeated': repeated, 'resolved': resolved,
                           'errors': source_errors}
                errors += source_errors
                summaries.append(summary)
                print('HTML_SUMMARY ' + json.dumps(summary, ensure_ascii=False))
                if pages == 0:
                    errors += 1
            if args.audit:
                append_log(out_dir / 'html_run_history.jsonl',
                           {'started_utc': utc_now(), 'mode': 'html_audit', 'sources': summaries,
                            'status': 'ok' if not errors else 'error'})
    except (ValueError, RuntimeError, OSError, json.JSONDecodeError) as exc:
        print(f'HTML_OPS_ERROR: {type(exc).__name__}: {str(exc)[:100]}', file=sys.stderr)
        return 2
    print('HTML_REVIEW_INBOX: local-only; PostgreSQL READ-ONLY; no RAG publication')
    if not args.audit:
        print('HTML_PREVIEW_ONLY: no review records written')
    return 1 if errors else 0


if __name__ == '__main__':
    raise SystemExit(run())
