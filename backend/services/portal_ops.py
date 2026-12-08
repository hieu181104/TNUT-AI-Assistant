from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import time

from sqlalchemy import select, text

BASE_DIR = Path(__file__).resolve().parents[1]
LOG_DIR = BASE_DIR / "logs" / "portal_ops"
SYNC_LOCK = 908_202_641
WORKER_LOCK = 908_202_642
RECOVERY_MARKER = "[PORTAL_OPS_RECOVERED_ONCE]"


def now_utc():
    return datetime.now(timezone.utc)


def build_parser():
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--sync", action="store_true", help="One Portal scan (dry-run unless --import-new)")
    mode.add_argument("--worker", action="store_true", help="Process queued jobs, bounded one-shot worker")
    mode.add_argument("--inspect-stale", action="store_true", help="Read-only inspection of stale Portal jobs")
    p.add_argument("--import-new", action="store_true", help="Queue new public PDFs (OCR requires approval)")
    p.add_argument("--check-updates", action="store_true", help="Compare known PDF hashes (may download PDFs)")
    p.add_argument("--version-updates", action="store_true", help="Queue changed PDFs as INACTIVE new versions")
    p.add_argument("--include-html", action="store_true",
                   help="With --import-new: also capture HTML-only / video-reference articles (inactive)")
    p.add_argument("--include-office", action="store_true",
                   help="With --import-new: also accept public Drive DOCX/PPTX attachments (inactive)")
    p.add_argument("--ignore-skip-cache", action="store_true",
                   help="With --import-new: re-inspect articles earlier found to have nothing importable")
    p.add_argument("--max-minutes", type=int, default=120,
                   help="Sync: stop starting new articles after N minutes (default 120)")
    p.add_argument("--sections", choices=("tb", "hd", "both"), default="both")
    p.add_argument("--list-pages", type=int, default=2)
    p.add_argument("--max-posts", type=int, default=34)
    p.add_argument("--max-imports", type=int, default=2)
    p.add_argument("--max-jobs", type=int, default=3)
    p.add_argument("--max-worker-seconds", type=int, default=1800)
    p.add_argument("--recover-stale", action="store_true", help="Worker: requeue eligible stale Portal job once")
    p.add_argument("--stale-hours", type=int, default=24)
    p.add_argument("--max-recover", type=int, default=2)
    return p


def parse_args(argv=None):
    p = build_parser()
    a = p.parse_args(argv)
    if not (0 <= a.list_pages <= 20 and 1 <= a.max_posts <= 250 and 1 <= a.max_imports <= 10):
        p.error("--list-pages 0..20, --max-posts 1..250, --max-imports 1..10")
    if not 0 <= a.max_minutes <= 600:
        p.error("--max-minutes 0..600")
    if not (1 <= a.max_jobs <= 10 and 60 <= a.max_worker_seconds <= 7200):
        p.error("--max-jobs 1..10 and --max-worker-seconds 60..7200")
    if not (24 <= a.stale_hours <= 720 and 1 <= a.max_recover <= 10):
        p.error("--stale-hours 24..720 and --max-recover 1..10")
    if (a.import_new or a.check_updates or a.version_updates) and not a.sync:
        p.error("import and update options apply only to --sync")
    if (a.include_html or a.include_office) and not a.import_new:
        p.error("--include-html/--include-office require --import-new")
    if a.check_updates and not a.import_new:
        p.error("--check-updates requires --import-new; preview mode does not compare PDFs")
    if a.version_updates and not (a.import_new and a.check_updates):
        p.error("--version-updates requires --import-new --check-updates")
    if a.recover_stale and not a.worker:
        p.error("--recover-stale requires --worker")
    return a


@contextmanager
def advisory_lock(key):
    """Session-level PostgreSQL advisory lock. Non-blocking; release on exit.

    Prevents duplicate *v2.4* scheduled processes, not legacy manually
    started `process_jobs.py --loop` or old Collector processes.
    """
    from db_session import SessionLocal
    with SessionLocal() as session:
        engine = session.get_bind()
    with engine.connect() as conn:
        acquired = bool(conn.execute(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": key}
        ).scalar_one())
        conn.commit()
        if not acquired:
            yield False
            return
        try:
            yield True
        finally:
            try:
                conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
                conn.commit()
            except Exception:
                conn.rollback()
                raise


def write_event(kind: str, event: dict):
    """Small structured JSONL, without post titles, tokens, URLs or OCR text."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = LOG_DIR / f"{kind}_runs.jsonl"
    if path.exists() and path.stat().st_size > 10 * 1024 * 1024:
        backup = path.with_suffix(".jsonl.1")
        os.replace(path, backup)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")


def requeue_eligibility(*, job_status: str, job_type: str, doc_status: str,
                        doc_active: bool, doc_source_type: str, doc_url: str,
                        existing_chunks: bool, pdf_exists: bool,
                        error_message: str | None) -> str:
    """Fail-closed decision for a single old Portal ingestion task."""
    if job_status != "processing" or job_type != "ingest":
        return "not_processing_ingest"
    if doc_status != "processing" or doc_active:
        return "document_not_inactive_processing"
    if doc_source_type != "pdf" or not isinstance(doc_url, str) or not doc_url.startswith(
        "https://portal.tnut.edu.vn/#/home/listbaiviet/"
    ):
        return "not_portal_pdf"
    if existing_chunks:
        return "chunks_exist"
    if not pdf_exists:
        return "pdf_missing"
    if RECOVERY_MARKER in (error_message or ""):
        return "already_recovered_once"
    return "eligible"


def inspect_or_recover_stale(*, apply: bool, stale_hours: int,
                             max_recover: int) -> dict:
    """Only queued->processing crash recovery; NEVER retries failed jobs.

    Caller must hold WORKER_LOCK and ensure old/manual workers are stopped.
    No changes to document/chunks/embeddings except job status reset.
    """
    import sqlalchemy as sa
    from db_session import SessionLocal
    from models.entities import Document, DocumentChunk, DocumentProcessingJob
    from services.portal_auto_sync import resolve_stored_pdf
    cutoff = now_utc() - timedelta(hours=stale_hours)
    outcomes: dict[str, int] = {"examined": 0, "eligible": 0, "requeued": 0}
    with SessionLocal.begin() as db:
        stmt = (select(DocumentProcessingJob)
                .where(DocumentProcessingJob.status == "processing")
                .where(DocumentProcessingJob.started_at.is_not(None))
                .where(DocumentProcessingJob.started_at < cutoff)
                .order_by(DocumentProcessingJob.started_at.asc())
                .limit(100))
        if apply:
            stmt = stmt.with_for_update(skip_locked=True)
        for job in db.scalars(stmt).all():
            outcomes["examined"] += 1
            doc = db.get(Document, job.document_id)
            if doc is None:
                reason = "document_missing"
            else:
                chunks_exist = db.scalar(sa.select(DocumentChunk.id).where(
                    DocumentChunk.document_id == doc.id).limit(1)) is not None
                path = resolve_stored_pdf(doc.storage_path) if doc.source_type == "pdf" else None
                reason = requeue_eligibility(
                    job_status=job.status, job_type=job.job_type,
                    doc_status=doc.status, doc_active=bool(doc.is_active),
                    doc_source_type=doc.source_type, doc_url=doc.source_url,
                    existing_chunks=chunks_exist, pdf_exists=bool(path),
                    error_message=job.error_message,
                )
            if reason == "eligible":
                outcomes["eligible"] += 1
                if apply and outcomes["requeued"] < max_recover:
                    job.status = "queued"
                    job.started_at = None
                    job.finished_at = None
                    job.error_message = RECOVERY_MARKER + " stale processing job requeued"
                    outcomes["requeued"] += 1
            else:
                outcomes[reason] = outcomes.get(reason, 0) + 1
    return outcomes


def run_sync(args) -> dict:
    from services.portal_auto_sync import parse_args as parse_collector, run_cycle
    argv = ["--sections", args.sections,
            "--list-pages", str(args.list_pages),
            "--max-posts", str(args.max_posts),
            "--max-imports", str(args.max_imports),
            "--max-minutes", str(getattr(args, "max_minutes", 0))]
    if args.import_new:
        argv.append("--ingest")
    if args.check_updates:
        argv.append("--check-updates")
    if args.version_updates:
        argv.append("--version-updates")
    # Without these two flags the collector only accepts articles whose Drive
    # preview is a PDF; every HTML-only, video or DOCX/PPTX article is skipped
    # as "no supported public Drive attachment".
    if getattr(args, "include_html", False):
        argv.append("--include-html")
    if getattr(args, "include_office", False):
        argv.append("--include-office")
    if getattr(args, "ignore_skip_cache", False):
        argv.append("--ignore-skip-cache")
    collector_args = parse_collector(argv)
    return run_cycle(collector_args)


def run_worker(args) -> dict:
    """Call the same claim/process/fail operations as process_jobs.py."""
    from process_jobs import claim_job, process_job, fail_job
    result = {"attempted_jobs": 0, "succeeded_jobs": 0,
              "failed_jobs": 0, "auto_published_jobs": 0}
    if args.recover_stale:
        result["recovery"] = inspect_or_recover_stale(
            apply=True, stale_hours=args.stale_hours, max_recover=args.max_recover)
    deadline = time.monotonic() + args.max_worker_seconds
    for _ in range(args.max_jobs):
        if time.monotonic() >= deadline:
            break
        job_id = claim_job()
        if job_id is None:
            break
        print(f"Processing job: {job_id}", flush=True)
        result["attempted_jobs"] += 1
        try:
            published, reason = process_job(job_id)
        except Exception as exc:
            fail_job(job_id, exc)
            result["failed_jobs"] += 1
            print(f"Job failed: {type(exc).__name__}: {exc}", flush=True)
        else:
            result["succeeded_jobs"] += 1
            result["auto_published_jobs"] += int(bool(published))
            print(f"Job succeeded; published={published} ({reason})", flush=True)
    return result


def main(argv=None) -> int:
    args = parse_args(argv)
    kind = "sync" if args.sync else "worker" if args.worker else "stale"
    key = SYNC_LOCK if args.sync else WORKER_LOCK
    start = now_utc()
    event = {"start_utc": start.isoformat(), "mode": kind, "pid": os.getpid()}
    code = 0
    try:
        with advisory_lock(key) as acquired:
            if not acquired:
                print("SKIP_LOCKED: another v2.4 process owns this role", flush=True)
                event.update(status="skipped_locked")
            else:
                if args.sync:
                    counts = run_sync(args)
                    event.update(status="ok" if not counts.get("failed") else "partial_failure",
                                 counts=counts)
                    if counts.get("failed"):
                        code = 2
                elif args.worker:
                    worker_result = run_worker(args)
                    event.update(status="ok" if not worker_result["failed_jobs"]
                                 else "partial_failure", result=worker_result)
                    if worker_result["failed_jobs"]:
                        code = 2
                else:
                    event.update(status="ok", result=inspect_or_recover_stale(
                        apply=False, stale_hours=args.stale_hours,
                        max_recover=args.max_recover))
    except Exception as exc:
        code = 1
        event.update(status="failed", error_type=type(exc).__name__)
        print(f"OPS_FAILED: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
    finally:
        event["finish_utc"] = now_utc().isoformat()
        event["elapsed_seconds"] = round((now_utc() - start).total_seconds(), 3)
        try:
            write_event(kind, event)
        except OSError as exc:
            print(f"OPS_LOG_FAILED: {exc}", file=sys.stderr)
            code = 1
    print(f"PORTAL_OPS: {event['status']}; log={LOG_DIR / (kind + '_runs.jsonl')}", flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
