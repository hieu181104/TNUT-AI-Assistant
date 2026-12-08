from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import text

from services.tnut_web_review_queue import DEFAULT_DB
from services.tnut_web_audit_ops import DEFAULT_OUTPUT

BACKEND = Path(__file__).resolve().parents[1]
CMD = ("run_portal_sync.cmd", "run_portal_worker.cmd", "run_tnut_web_audit_review.cmd",
       "run_tnut_web_approved_ingest.cmd")


def local_snapshot(db_path: Path = DEFAULT_DB) -> dict:
    if not db_path.is_file():
        raise RuntimeError("Local Review Inbox database missing")
    # SQLite read-only URI: avoid initializing tables in a health check.
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        cases = dict(db.execute("SELECT review_status, COUNT(*) FROM review_cases GROUP BY review_status"))
        approvals = dict(db.execute("SELECT state, COUNT(*) FROM web_ingest_approvals GROUP BY state"))
        pending_long = db.execute("""
            SELECT COUNT(*) FROM web_ingest_approvals
             WHERE state='processing' AND updated_at_utc < ?
        """, ((datetime.now(timezone.utc).replace(microsecond=0)
                .isoformat(timespec='seconds')[:10]),)).fetchone()[0]
    return {'review_cases': cases, 'approvals': approvals,
            'processing_before_today_utc': pending_long}


def postgres_snapshot(*, factory=None) -> dict:
    from database import engine
    active_engine = factory or engine
    with active_engine.connect() as db:
        name = db.scalar(text("SELECT current_database()"))
        if name != "tnut_ai":
            raise RuntimeError(f"Unexpected database {name!r}; expected tnut_ai")
        version = db.scalar(text("SELECT version_num FROM alembic_version LIMIT 1"))
        pgvector = db.scalar(text("SELECT extversion FROM pg_extension WHERE extname='vector'"))
        docs = dict(db.execute(text("SELECT status, COUNT(*) FROM documents GROUP BY status")).all())
        jobs = dict(db.execute(text("SELECT status, COUNT(*) FROM document_processing_jobs GROUP BY status")).all())
        bad_pub = db.scalar(text("""
            SELECT COUNT(*) FROM documents
             WHERE is_active=true AND (status <> 'ready' OR scope_type='unknown')
        """))
        bad_chunks = db.scalar(text("""
            SELECT COUNT(*) FROM document_chunks c
            JOIN documents d ON d.id=c.document_id
            WHERE c.is_active=true AND (d.is_active=false OR c.embedding IS NULL)
        """))
        active_without_chunks = db.scalar(text("""
            SELECT COUNT(*) FROM documents d
             WHERE d.is_active=true AND NOT EXISTS (
                 SELECT 1 FROM document_chunks c WHERE c.document_id=d.id AND c.is_active=true
             )
        """))
        stale_jobs = db.scalar(text("""
            SELECT COUNT(*) FROM document_processing_jobs
             WHERE status='processing' AND started_at < (now() - interval '2 hours')
        """))
    return {'database': name, 'alembic': version, 'pgvector': pgvector,
            'documents': docs, 'jobs': jobs, 'bad_publication': bad_pub,
            'bad_active_chunks': bad_chunks, 'active_without_chunks': active_without_chunks,
            'stale_jobs_over_2h': stale_jobs}


def audit_log_snapshot(path: Path = DEFAULT_OUTPUT / 'run_history.jsonl') -> dict:
    if not path.is_file():
        return {'present': False}
    with path.open('rb') as fp:
        fp.seek(0, 2)
        size = fp.tell()
        fp.seek(max(0, size - 131072))
        raw = fp.read().splitlines()
    for item in reversed(raw):
        try:
            obj = json.loads(item)
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(obj, dict) and 'status' in obj:
            return {'present': True, 'last_status': obj.get('status'),
                    'last_finished_utc': obj.get('finished_utc'),
                    'last_mode': obj.get('mode')}
    return {'present': True, 'last_status': 'unreadable'}


def evaluate(local: dict, pg: dict, log: dict, cmd_missing: list[str]) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    if cmd_missing:
        errors.append('missing_scheduler_scripts')
    if pg.get('alembic') not in ('b7a6c2d91e40', 'c9d8f0a127ac', 'd4f0c2b83711'):
        warnings.append('alembic_head_not_expected_check_migrations')
    if not pg.get('pgvector'):
        errors.append('pgvector_extension_missing')
    if pg.get('bad_publication'):
        errors.append('active_documents_with_invalid_state')
    if pg.get('bad_active_chunks'):
        errors.append('inconsistent_active_chunks')
    if pg.get('active_without_chunks'):
        errors.append('active_documents_without_active_chunks')
    if pg.get('stale_jobs_over_2h'):
        warnings.append('stale_processing_jobs_require_review')
    if local.get('processing_before_today_utc'):
        warnings.append('stale_ingest_approval_processing_require_reconciliation')
    if pg.get('jobs', {}).get('failed'):
        warnings.append('failed_processing_jobs_exist')
    if local.get('approvals', {}).get('failed') or local.get('approvals', {}).get('blocked'):
        warnings.append('blocked_or_failed_approvals_require_review')
    if not log.get('present'):
        warnings.append('web_audit_run_history_missing')
    elif log.get('last_status') != 'ok':
        warnings.append('last_web_audit_not_ok')
    return errors, warnings


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--check', action='store_true', required=True)
    args = p.parse_args(argv)
    try:
        local = local_snapshot()
        pg = postgres_snapshot()
        log = audit_log_snapshot()
        missing = [name for name in CMD if not (BACKEND / name).is_file()]
        errors, warnings = evaluate(local, pg, log, missing)
        print('BACKEND_ACCEPTANCE ' + json.dumps({
            'status': 'error' if errors else ('warning' if warnings else 'ok'),
            'postgres': pg, 'local_review': local, 'web_audit': log,
            'errors': errors, 'warnings': warnings,
        }, ensure_ascii=False, default=str))
        print('READ_ONLY: no file changes, no PostgreSQL writes, no jobs queued or activated')
        return 2 if errors else 0
    except Exception as exc:
        print(f'BACKEND_ACCEPTANCE_ERROR: {type(exc).__name__}: {str(exc)[:160]}', file=sys.stderr)
        return 2

if __name__ == '__main__':
    raise SystemExit(main())
