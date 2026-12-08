from __future__ import annotations

import argparse
import json
import tempfile
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

from services.tnut_web_ingest import (
    Article, Attachment, SUPPORTED, check_article_url,
    download_file, inspect_article,
)
from services.tnut_web_registry import (
    choose_existing, load_history, matching_existing_documents,
    validate_entry, version_decision,
)
from services.tnut_web_sync import (
    Candidate, SyncSummary, discover_candidates,
    MAX_PAGES, MAX_ARTICLES, MAX_FILES_PER_ARTICLE,
)

SOURCES = ('admission', 'main')
MAX_DOWNLOADS = 8


@dataclass
class AuditSummary:
    source: str
    html_pages: int = 0
    discovered_articles: int = 0
    selected_files: int = 0
    sensitive_skipped: int = 0
    downloads_attempted: int = 0
    results: dict[str, int] = field(default_factory=dict)
    errors: int = 0
    warnings: list[str] = field(default_factory=list)


def validate_limits(args: argparse.Namespace) -> None:
    for field_name, upper in (
        ('max_pages', MAX_PAGES),
        ('max_articles', MAX_ARTICLES),
        ('max_files_per_article', MAX_FILES_PER_ARTICLE),
        ('max_downloads', MAX_DOWNLOADS),
    ):
        value = getattr(args, field_name)
        if not isinstance(value, int) or not 1 <= value <= upper:
            raise ValueError(f'--{field_name.replace("_", "-")} must be 1..{upper}')
    if args.article_url and args.source == 'both':
        raise ValueError('--article-url requires exactly one --source (main or admission)')
    if args.article_url:
        check_article_url(args.article_url, args.source)


def classify_snapshot(db, article: Article, attachment: Attachment, sha: str, size: int) -> dict:
    """Read-only classification. Exact file bytes, never title-based guesses."""
    validate_entry(article, attachment, sha, size)
    history = load_history(db, article.source, article.url, attachment.url)
    if history:
        status = version_decision([item.sha256 for item in history], sha)
        latest = history[-1]
        return {'status': status,
                'document_id': str(latest.document_id),
                'version_no': latest.version_no}
    matched = matching_existing_documents(db, SUPPORTED[attachment.kind], sha, size)
    document, kind = choose_existing(matched, article.url)
    if document is not None:
        return {'status': 'unregistered_existing',
                'document_id': str(document.id), 'match_kind': kind}
    if kind == 'ambiguous_same_hash':
        return {'status': 'ambiguous_same_hash'}
    return {'status': 'new_unregistered'}


def audit_one(article: Article, attachment: Attachment) -> dict:
    """Download to temporary storage and SELECT data. No DB write statements."""
    from db_session import SessionLocal
    with tempfile.TemporaryDirectory(prefix='tnut_web_audit_') as dirname:
        path = Path(dirname) / ('verified.' + SUPPORTED[attachment.kind])
        size, sha = download_file(attachment, article.source, path)
        validate_entry(article, attachment, sha, size)
        with SessionLocal() as db:
            decision = classify_snapshot(db, article, attachment, sha, size)
        return {'bytes': size, 'sha256': sha, **decision}


def single_article_candidates(args: argparse.Namespace, summary: AuditSummary) -> list[Candidate]:
    article, _ = inspect_article(args.source, args.article_url)
    summary.html_pages = 1
    summary.discovered_articles = 1
    chosen = article.attachments[:args.max_files_per_article]
    summary.selected_files = len(chosen)
    print(f'ARTICLE [{args.source}] {article.title} | selected={len(chosen)}')
    for file in chosen:
        print(f'  FILE [{file.index}] {file.kind} {file.name} | {file.url}')
    return [Candidate(article, file) for file in chosen]


def bulk_candidates(args: argparse.Namespace, source: str, summary: AuditSummary) -> list[Candidate]:
    before = SyncSummary(source)
    selected = discover_candidates(source, args, before)
    summary.html_pages = before.html_pages
    summary.discovered_articles = before.discovered_articles
    summary.selected_files = len(selected)
    summary.sensitive_skipped = before.sensitive_skipped
    summary.errors += before.error_count
    summary.warnings.extend(before.warnings[:10])
    return selected


def run_audit(candidates: list[Candidate], budget: int, summary: AuditSummary,
              auditor=audit_one, sleeper=time.sleep) -> None:
    counts = Counter()
    for candidate in candidates[:budget]:
        if summary.downloads_attempted:
            sleeper(1)
        summary.downloads_attempted += 1
        article, attachment = candidate.article, candidate.attachment
        try:
            result = auditor(article, attachment)
            status = result['status']
            counts[status] += 1
            details = ' '.join(f'{k}={v}' for k, v in result.items() if k not in ('status', 'sha256'))
            print(f'AUDIT [{article.source}] [{attachment.index}] {attachment.kind} {attachment.name} | '
                  f'{status} | SHA256={result["sha256"]} | {details}')
        except Exception as exc:
            summary.errors += 1
            if len(summary.warnings) < 10:
                summary.warnings.append(f'AUDIT_ERROR [{article.source}]: {type(exc).__name__}: {str(exc)[:150]}')
            print(f'AUDIT_ERROR [{article.source}] [{attachment.index}] {attachment.kind} (see summary)')
    summary.results = dict(counts)
    if len(candidates) > budget:
        print(f'AUDIT_LIMIT_REACHED: {len(candidates)-budget} selected attachments not downloaded')


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', choices=(*SOURCES, 'both'), default='admission')
    parser.add_argument('--article-url', help='Inspect only a public article URL; requires one --source')
    parser.add_argument('--max-pages', type=int, default=10)
    parser.add_argument('--max-articles', type=int, default=6)
    parser.add_argument('--max-files-per-article', type=int, default=2)
    parser.add_argument('--max-downloads', type=int, default=3, help='Global download budget, max 8')
    parser.add_argument('--audit', action='store_true', help='Opt-in download + SHA256 + READ ONLY DB comparison')
    parser.add_argument('--report', help='Optional local JSON report path (no DB change)')
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        validate_limits(args)
    except ValueError as exc:
        parser.error(str(exc))

    remaining = args.max_downloads
    summaries = []
    for source in SOURCES if args.source == 'both' else (args.source,):
        summary = AuditSummary(source)
        try:
            candidates = (single_article_candidates(args, summary) if args.article_url
                          else bulk_candidates(args, source, summary))
            if args.audit:
                if remaining:
                    run_audit(candidates, remaining, summary)
                    remaining -= summary.downloads_attempted
                elif candidates:
                    print('AUDIT_LIMIT_REACHED: global file download budget exhausted')
        except Exception as exc:
            summary.errors += 1
            if len(summary.warnings) < 10:
                summary.warnings.append(f'SOURCE_ERROR: {type(exc).__name__}: {str(exc)[:160]}')
        print('SUMMARY ' + json.dumps(asdict(summary), ensure_ascii=False))
        summaries.append(summary)
    if args.report:
        filename = Path(args.report).expanduser()
        filename.parent.mkdir(parents=True, exist_ok=True)
        filename.write_text(json.dumps([asdict(s) for s in summaries], ensure_ascii=False, indent=2),
                            encoding='utf-8')
        print(f'LOCAL_REPORT {filename.resolve()}')
    if args.audit:
        print('AUDIT_READ_ONLY: no documents/jobs/registry writes or publication changes')
    else:
        print('PREVIEW_ONLY: no file downloads or database access/writes')
    return 0 if summaries and any(s.html_pages for s in summaries) and not any(s.errors for s in summaries) else 1


if __name__ == '__main__':
    raise SystemExit(main())
