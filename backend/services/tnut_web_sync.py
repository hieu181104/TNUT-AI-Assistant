from __future__ import annotations

import argparse
import os
import json
import sys
import tempfile
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable
import time

from services.tnut_web_discovery import SafeClient, crawl
from services.tnut_web_ingest import (
    Article, Attachment, SUPPORTED, download_file, ingest_attachment,
    inspect_article, sensitive_candidate,
)

SOURCES = ("admission", "main")
MAX_PAGES = 20
MAX_ARTICLES = 20
MAX_FILES_PER_ARTICLE = 8
MAX_IMPORTS = 3
MAX_DOWNLOADS = 8


@dataclass
class SyncSummary:
    source: str
    html_pages: int = 0
    discovered_articles: int = 0
    eligible_articles: int = 0
    files_found: int = 0
    files_selected: int = 0
    sensitive_skipped: int = 0
    skipped_no_supported_files: int = 0
    downloads_attempted: int = 0
    queued: int = 0
    duplicate_bytes: int = 0
    changed_requires_review: int = 0
    error_count: int = 0
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Candidate:
    article: Article
    attachment: Attachment


def validate_limits(args: argparse.Namespace) -> None:
    limits = {
        "max_pages": MAX_PAGES,
        "max_articles": MAX_ARTICLES,
        "max_files_per_article": MAX_FILES_PER_ARTICLE,
        "max_imports": MAX_IMPORTS,
        "max_downloads": MAX_DOWNLOADS,
    }
    for name, maximum in limits.items():
        value = getattr(args, name)
        if not isinstance(value, int) or not (1 <= value <= maximum):
            raise ValueError(f"--{name.replace('_', '-')} must be between 1 and {maximum}")
    if args.max_downloads < args.max_imports:
        raise ValueError("--max-downloads must be at least --max-imports")
    if args.import_new and not args.accept_inactive_review:
        raise ValueError("--import-new requires --accept-inactive-review (all new documents stay inactive)")


def discover_candidates(source: str, args: argparse.Namespace, summary: SyncSummary,
                        client: SafeClient | None = None) -> list[Candidate]:
    """Freshly re-check detail HTML with v2 before selecting attachments.

    Do not assume a discovery result implies file contents are public or valid.
    """
    client = client or SafeClient()
    if os.getenv('TNUT_WEB_USE_CATALOG') == '1':
        from services.tnut_web_coverage import catalog_candidates
        result = catalog_candidates(source, args.max_articles, 'binary', rotate=getattr(args,'audit',False))
        if not result.articles:
            # Start-up fallback; the catalog is built incrementally.
            result = crawl(source, client=client, max_pages=args.max_pages, max_articles=args.max_articles)
    else:
        result = crawl(source, client=client, max_pages=args.max_pages,
                       max_articles=args.max_articles)
    summary.html_pages = result.pages_fetched
    summary.discovered_articles = len(result.articles)
    summary.sensitive_skipped += result.skipped_sensitive
    for err in result.errors:
        summary.error_count += 1
        if len(summary.warnings) < 10:
            summary.warnings.append(err)

    selected: list[Candidate] = []
    for preview in result.articles:
        # Additional screening beyond discovery v1. Don't print sensitive titles.
        if sensitive_candidate(preview.title) or sensitive_candidate(preview.url):
            summary.sensitive_skipped += 1
            print("SKIP_SENSITIVE: potential personal-data article (details withheld)")
            continue
        try:
            article, _ = inspect_article(source, preview.url, client=client)
        except (ValueError, RuntimeError, OSError) as exc:
            if "personal-data" in str(exc).lower():
                summary.sensitive_skipped += 1
                print("SKIP_SENSITIVE: potential personal-data article (details withheld)")
                continue
            summary.error_count += 1
            if len(summary.warnings) < 10:
                summary.warnings.append(f"SKIP article [{source}]: {type(exc).__name__}: {str(exc)[:120]}")
            continue
        summary.eligible_articles += 1
        summary.files_found += len(article.attachments)
        files = article.attachments[: args.max_files_per_article]
        summary.files_selected += len(files)
        print(f"ARTICLE [{source}] {article.title[:110]} | supported_files={len(article.attachments)} | selected={len(files)}")
        if not files:
            summary.skipped_no_supported_files += 1
            print("  SKIP_NO_SUPPORTED_FILES (HTML-only import remains manual in v2)")
        for item in files:
            print(f"  FILE [{item.index}] {item.kind} {item.name} | {item.url}")
            selected.append(Candidate(article, item))
    return selected


def import_candidates(candidates: Iterable[Candidate], args: argparse.Namespace,
                      summary: SyncSummary) -> None:
    if not args.import_new:
        return
    for candidate in candidates:
        if summary.queued >= args.max_imports or summary.downloads_attempted >= args.max_downloads:
            print("IMPORT_LIMIT_REACHED: remaining selected files were not downloaded")
            break
        article, attachment = candidate.article, candidate.attachment
        if summary.downloads_attempted:
            time.sleep(1.0)  # polite pacing between document requests
        summary.downloads_attempted += 1
        try:
            with tempfile.TemporaryDirectory(prefix="tnut_web_sync_") as directory:
                staged = Path(directory) / f"staged.{SUPPORTED[attachment.kind]}"
                size, digest = download_file(attachment, article.source, staged)
                document_id, outcome = ingest_attachment(article, attachment, staged, digest, size)
        except Exception as exc:
            summary.error_count += 1
            if len(summary.warnings) < 10:
                summary.warnings.append(
                    f"IMPORT_ERROR [{article.source}] {attachment.name[:65]}: "
                    f"{type(exc).__name__}: {str(exc)[:130]}")
            print(f"IMPORT_ERROR [{article.source}] {attachment.name[:65]} (see summary)")
            continue
        if outcome in ("queued", "duplicate_bytes", "changed_requires_review"):
            setattr(summary, outcome, getattr(summary, outcome) + 1)
        else:
            summary.error_count += 1
            summary.warnings.append(f"Unexpected import outcome: {outcome}")
        print(f"IMPORT {outcome} | document={document_id} | bytes={size} | "
              f"SHA256={digest} | publication=INACTIVE")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", choices=(*SOURCES, "both"), default="admission")
    p.add_argument("--max-pages", type=int, default=10, help="Per source (1..20)")
    p.add_argument("--max-articles", type=int, default=6, help="Per source (1..20)")
    p.add_argument("--max-files-per-article", type=int, default=3, help="Per article (1..8)")
    p.add_argument("--import-new", action="store_true", help="Opt-in: download and queue bounded file attachments")
    p.add_argument("--accept-inactive-review", action="store_true",
                   help="Acknowledge that each queued file still requires human review; no publication")
    p.add_argument("--max-imports", type=int, default=1, help="Max new documents queued per run (1..3)")
    p.add_argument("--max-downloads", type=int, default=3, help="Max file download attempts per run (1..8)")
    p.add_argument("--report", help="Optional local JSON summary output (does not write DB)")
    return p


def main(argv=None) -> int:
    p = build_parser()
    args = p.parse_args(argv)
    try:
        validate_limits(args)
    except ValueError as exc:
        p.error(str(exc))
    outputs: list[SyncSummary] = []
    sources = SOURCES if args.source == "both" else (args.source,)
    # Shared budget across BOTH sources; do not allow each source to import N files.
    used_downloads, used_imports = 0, 0
    for source in sources:
        summary = SyncSummary(source)
        try:
            selected = discover_candidates(source, args, summary)
            if args.import_new:
                source_args = argparse.Namespace(**vars(args))
                source_args.max_downloads -= used_downloads
                source_args.max_imports -= used_imports
                if source_args.max_downloads > 0 and source_args.max_imports > 0:
                    import_candidates(selected, source_args, summary)
                else:
                    print("IMPORT_LIMIT_REACHED: global batch budget exhausted")
                used_downloads += summary.downloads_attempted
                used_imports += summary.queued
        except (ValueError, RuntimeError, OSError) as exc:
            summary.error_count += 1
            summary.warnings.append(f"SOURCE_ERROR: {type(exc).__name__}: {str(exc)[:180]}")
        outputs.append(summary)
        print(f"SUMMARY {json.dumps(asdict(summary), ensure_ascii=False)}")
    if args.report:
        output = Path(args.report).expanduser()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps([asdict(s) for s in outputs], ensure_ascii=False, indent=2),
                          encoding="utf-8")
        print(f"LOCAL_REPORT {output.resolve()}")
    if not args.import_new:
        print("DRY_RUN_ONLY: no file downloads, database writes, chunks, embeddings or publication")
    else:
        print("IMPORT_MODE: new documents queued INACTIVE; human review required")
    if not any(s.html_pages for s in outputs):
        return 1
    return 0 if not any(s.error_count for s in outputs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
