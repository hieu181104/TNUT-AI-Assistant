"""No DB/website traffic: acceptance test pure evaluation and local snapshots."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from tools.backend_acceptance import evaluate, local_snapshot, audit_log_snapshot


class BackendAcceptanceTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.folder = Path(td.name)

    def healthy(self):
        return ({'approvals':{}, 'review_cases':{}, 'processing_before_today_utc':0},
                {'alembic':'b7a6c2d91e40','pgvector':'0.8', 'documents':{},'jobs':{},
                 'bad_publication':0,'bad_active_chunks':0,'active_without_chunks':0,
                 'stale_jobs_over_2h':0},
                {'present':True,'last_status':'ok'})

    def test_healthy_no_warning(self):
        self.assertEqual(evaluate(*self.healthy(), []), ([], []))

    def test_inconsistent_active_document_is_error(self):
        local, pg, log = self.healthy()
        pg['bad_publication']=1
        errors, _ = evaluate(local, pg, log, [])
        self.assertIn('active_documents_with_invalid_state', errors)

    def test_missing_cmd_is_error(self):
        errors, _ = evaluate(*self.healthy(), ['run_portal_worker.cmd'])
        self.assertIn('missing_scheduler_scripts', errors)

    def test_failed_jobs_are_warning(self):
        local, pg, log = self.healthy()
        pg['jobs']={'failed':3}
        errors, warnings = evaluate(local, pg, log, [])
        self.assertFalse(errors)
        self.assertIn('failed_processing_jobs_exist', warnings)

    def test_stuck_approval_is_warning(self):
        local, pg, log = self.healthy()
        local['processing_before_today_utc']=1
        errors, warnings = evaluate(local, pg, log, [])
        self.assertFalse(errors)
        self.assertIn('stale_ingest_approval_processing_require_reconciliation', warnings)

    def test_local_snapshot_read_only(self):
        db_path = self.folder / 'review.sqlite3'
        # SQLite connection context manager commits but does not close the connection.
        # Explicit close is required before TemporaryDirectory cleanup on Windows.
        with closing(sqlite3.connect(db_path)) as db:
            with db:
                db.execute('CREATE TABLE review_cases (review_status TEXT)')
                db.execute('CREATE TABLE web_ingest_approvals (state TEXT,updated_at_utc TEXT)')
                db.execute('INSERT INTO review_cases VALUES (?)', ('pending',))
                db.execute('INSERT INTO web_ingest_approvals VALUES (?,?)', ('approved', '2026-11-13'))
        item = local_snapshot(db_path)
        self.assertEqual(item['review_cases']['pending'], 1)
        self.assertEqual(item['approvals']['approved'], 1)

    def test_log_last_line(self):
        path = self.folder/'run_history.jsonl'
        path.write_text('{"status":"error"}\n{"status":"ok","mode":"audit"}\n')
        self.assertEqual(audit_log_snapshot(path)['last_status'], 'ok')

    def test_missing_log_warning(self):
        local, pg, log = self.healthy()
        log={'present':False}
        _, warnings = evaluate(local, pg, log, [])
        self.assertIn('web_audit_run_history_missing', warnings)

if __name__ == '__main__': unittest.main()
