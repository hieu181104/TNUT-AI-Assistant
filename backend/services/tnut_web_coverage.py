from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from services.tnut_web_audit_ops import exclusive_lock, DEFAULT_OUTPUT, utc_now
from services.tnut_web_discovery import (
    SEEDS, SafeClient, PageParser, ArticlePreview, ScanResult,
    admission_article, file_kind, normalized, potentially_sensitive,
    relevant_main_link, safe_url,
)

CATALOG_DB = DEFAULT_OUTPUT / 'coverage_catalog.sqlite3'
MAX_PAGES_PER_SOURCE = 30
MAX_DISCOVERY_URLS_PER_SOURCE = 2500


@contextmanager
def catalog_db(path=CATALOG_DB):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute('''CREATE TABLE IF NOT EXISTS coverage_pages (
            source TEXT NOT NULL, url TEXT NOT NULL, preview_json TEXT,
            fetched_at TEXT, fail_count INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(source,url))''')
        db.execute('''CREATE TABLE IF NOT EXISTS coverage_cursors (
            consumer TEXT NOT NULL, source TEXT NOT NULL,
            offset INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(consumer,source))''')
        db.commit()
        yield db
    finally:
        db.close()


def seed_pages(db, source, extra_seeds=()):
    if source not in SEEDS: raise ValueError('Unknown source')
    for raw in (SEEDS[source], *extra_seeds):
        url = safe_url(raw, source)
        if url is None or url != raw:
            raise ValueError(f'Noncanonical or untrusted seed for {source}')
        db.execute('INSERT OR IGNORE INTO coverage_pages(source,url) VALUES (?,?)', (source,url))
    db.commit()


def parse_discovery(source, url, html):
    parser = PageParser()
    parser.feed(html)
    parser.close()
    is_article = admission_article(url) if source == 'admission' else (url != SEEDS[source] and
                                                                          bool(parser.title) and
                                                                          relevant_main_link(parser.title,url))
    title = parser.title or '(untitled)'
    preview = None
    if is_article and not potentially_sensitive(title) and not potentially_sensitive(url):
        attachments = []
        seen_files = set()
        possible = 0
        for href, link_text in parser.links:
            candidate = safe_url(href, source, url)
            if not candidate: continue
            kind = file_kind(candidate)
            if kind and candidate not in seen_files:
                attachments.append({'type':kind,'url':candidate})
                seen_files.add(candidate)
            elif not kind and any(k in normalized(link_text) for k in
                                  ('tai ve','xem online','tep dinh kem','download')):
                possible += 1
        preview = ArticlePreview(source=source, title=title[:200], url=url, kind='HTML',
                                 main_text_chars=parser.approximate_content_chars,
                                 attachments=attachments[:15], possible_attachments=possible)
    links = []
    for href, link_text in parser.links:
        target = safe_url(href, source, url)
        if not target or file_kind(target) or potentially_sensitive(link_text):
            continue
        follow = admission_article(target) if source == 'admission' else relevant_main_link(link_text,target)
        if follow and not potentially_sensitive(target):
            links.append(target)
    return preview, list(dict.fromkeys(links))[:150]


def scan_source(db, source, max_pages=12, *, client=None):
    if not 1 <= max_pages <= MAX_PAGES_PER_SOURCE:
        raise ValueError('Out-of-bounds coverage crawl budget')
    client = client or SafeClient()
    scanned = failures = added = 0
    # Prefer undiscovered pages; once exhausted, refresh least-recently fetched.
    for _ in range(max_pages):
        row = db.execute('''SELECT url FROM coverage_pages WHERE source=?
            ORDER BY (fetched_at IS NOT NULL), fetched_at ASC, url ASC LIMIT 1''', (source,)).fetchone()
        if not row: break
        url = row['url']
        try:
            html = client.get_html(url, source)
            preview, links = parse_discovery(source, url, html)
            db.execute('''UPDATE coverage_pages SET preview_json=?, fetched_at=?, fail_count=0
                          WHERE source=? AND url=?''',
                       (json.dumps(asdict(preview), ensure_ascii=False) if preview else None,
                        utc_now(), source, url))
            count = db.execute('SELECT COUNT(*) FROM coverage_pages WHERE source=?', (source,)).fetchone()[0]
            capacity = max(0, MAX_DISCOVERY_URLS_PER_SOURCE - count)
            for link in links[:capacity]:
                result = db.execute('INSERT OR IGNORE INTO coverage_pages(source,url) VALUES (?,?)', (source,link))
                added += result.rowcount
        except Exception as exc:
            failures += 1
            db.execute('''UPDATE coverage_pages SET fetched_at=?, fail_count=fail_count+1
                          WHERE source=? AND url=?''', (utc_now(), source, url))
            print(f'COVERAGE_WARN [{source}] {type(exc).__name__}; retry in a subsequent run')
        db.commit()
        scanned += 1
    pages_total = db.execute('SELECT COUNT(*) FROM coverage_pages WHERE source=?', (source,)).fetchone()[0]
    articles = db.execute('''SELECT COUNT(*) FROM coverage_pages
        WHERE source=? AND preview_json IS NOT NULL''',(source,)).fetchone()[0]
    return {'source':source,'scanned':scanned,'new_urls':added,'catalog_pages':pages_total,
            'articles':articles,'errors':failures}


def catalog_candidates(source: str, limit: int, consumer: str, *, rotate=True, path=CATALOG_DB) -> ScanResult:
    """Select moving article window. Different consumers have separate offsets."""
    if consumer not in ('binary','html') or not 1 <= limit <= 30:
        raise ValueError('Invalid catalog consumer or limit')
    with catalog_db(path) as db:
        rows = db.execute('''SELECT preview_json FROM coverage_pages
            WHERE source=? AND preview_json IS NOT NULL ORDER BY url''',(source,)).fetchall()
        output = ScanResult(source=source, seed=SEEDS[source])
        if consumer == 'html':
            # Rotate only HTML-only pages, otherwise early binary pages can
            # starve the HTML audit's small per-run download budget.
            rows = [r for r in rows if not (lambda p: p.get('attachments') or p.get('possible_attachments'))(json.loads(r[0]))]
        n = len(rows)
        if not n: return output
        saved = db.execute('SELECT offset FROM coverage_cursors WHERE consumer=? AND source=?',
                           (consumer,source)).fetchone()
        start = int(saved[0]) % n if saved else 0
        take = min(limit,n)
        output.articles = [ArticlePreview(**json.loads(rows[(start+i)%n][0])) for i in range(take)]
        output.pages_fetched = take  # catalog references, NOT new network requests
        if rotate:
            db.execute('''INSERT INTO coverage_cursors(consumer,source,offset) VALUES (?,?,?)
                ON CONFLICT(consumer,source) DO UPDATE SET offset=excluded.offset''',
                (consumer,source,(start+take)%n))
            db.commit()
        return output


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--scan', action='store_true', required=True)
    p.add_argument('--max-pages-per-source', type=int, default=12)
    p.add_argument('--seed-file', type=Path, help='Optional JSON object {admission:[url],main:[url]}')
    p.add_argument('--db', type=Path, default=CATALOG_DB)
    args = p.parse_args(argv)
    if not 1 <= args.max_pages_per_source <= MAX_PAGES_PER_SOURCE:
        p.error('max-pages-per-source must be 1..30')
    try:
        seeds = {}
        if args.seed_file:
            seeds = json.loads(args.seed_file.read_text(encoding='utf-8'))
            if not isinstance(seeds, dict) or any(k not in SEEDS or not isinstance(v,list) or len(v)>40
                                                   for k,v in seeds.items()):
                raise ValueError('Invalid seed file')
        with exclusive_lock(args.db.with_suffix('.lock')):
            with catalog_db(args.db) as db:
                for source in ('admission','main'):
                    seed_pages(db, source, seeds.get(source, []))
                    print('COVERAGE ' + json.dumps(scan_source(db,source,args.max_pages_per_source), ensure_ascii=False))
        print('COVERAGE_LOCAL_ONLY: no document download, PostgreSQL writes or RAG publication')
        return 0
    except Exception as exc:
        print(f'COVERAGE_ERROR {type(exc).__name__}: {str(exc)[:140]}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
