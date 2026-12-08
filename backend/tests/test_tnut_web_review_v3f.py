"""Offline unit tests: no network, PostgreSQL or original TNUT documents."""
from __future__ import annotations

import contextlib
import csv
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from services.tnut_web_ingest import Article, Attachment
from services.tnut_web_sync import Candidate
from services.tnut_web_review_queue import (
    connect, upsert_case, resolve_if_unchanged, case_counts, fetch_rows,
    change_status, export_csv, build_case_id,
)
from services.tnut_web_review_ops import run

SHA1 = 'a' * 64
SHA2 = 'b' * 64


def candidate(source='main', index=1):
    host = 'tnut.edu.vn' if source == 'main' else 'admission.tnut.edu.vn'
    attachment = Attachment(index, 'PDF', f'https://{host}/uploads/{index}.pdf', f'File {index}.pdf')
    article = Article(source, f'https://{host}/article-{index}.html', 'Sample public article', 0, (attachment,))
    return Candidate(article, attachment)


def fake_discovery(items):
    def discover(source, args, summary):
        summary.html_pages = 1
        summary.discovered_articles = len(items)
        return items
    return discover


class ReviewQueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db_path = Path(self.temp.name) / 'inbox.sqlite3'
        self.c = candidate()

    def record(self, sha=SHA1, status='new_unregistered'):
        with connect(self.db_path) as conn:
            return upsert_case(conn, article=self.c.article, attachment=self.c.attachment,
                               audit={'status': status, 'sha256': sha})

    def test_register_one_pending_case(self):
        key, created = self.record()
        self.assertTrue(created)
        with connect(self.db_path) as conn:
            self.assertEqual(case_counts(conn)['pending'], 1)
            self.assertEqual(fetch_rows(conn, 'pending')[0]['case_id'], key)

    def test_replay_updates_seen_without_duplicate(self):
        first, created = self.record()
        second, created = self.record()
        self.assertEqual(first, second)
        self.assertFalse(created)
        with connect(self.db_path) as conn:
            self.assertEqual(fetch_rows(conn, 'pending')[0]['seen_count'], 2)
            self.assertEqual(case_counts(conn)['pending'], 1)

    def test_new_hash_is_new_case(self):
        self.record(SHA1)
        self.record(SHA2, 'changed_requires_review')
        with connect(self.db_path) as conn:
            self.assertEqual(case_counts(conn)['pending'], 2)

    def test_reviewed_state_survives_replay(self):
        case_id, _ = self.record()
        with connect(self.db_path) as conn:
            self.assertTrue(change_status(conn, case_id, 'reviewed'))
        self.record()
        with connect(self.db_path) as conn:
            self.assertEqual(fetch_rows(conn, 'reviewed')[0]['seen_count'], 2)
            self.assertEqual(case_counts(conn)['pending'], 0)

    def test_dismissed_state_survives_replay(self):
        case_id, _ = self.record()
        with connect(self.db_path) as conn:
            self.assertTrue(change_status(conn, case_id, 'dismissed'))
        self.record()
        with connect(self.db_path) as conn:
            self.assertEqual(case_counts(conn)['dismissed'], 1)

    def test_exact_hash_auto_resolves_pending(self):
        self.record()
        with connect(self.db_path) as conn:
            n = resolve_if_unchanged(conn, article=self.c.article, attachment=self.c.attachment,
                                     audit={'status': 'unchanged', 'sha256': SHA1})
            self.assertEqual(n, 1)
            self.assertEqual(case_counts(conn)['resolved'], 1)
            self.assertEqual(case_counts(conn)['pending'], 0)

    def test_unrelated_hash_does_not_resolve(self):
        self.record()
        with connect(self.db_path) as conn:
            self.assertEqual(resolve_if_unchanged(
                conn, article=self.c.article, attachment=self.c.attachment,
                audit={'status': 'unchanged', 'sha256': SHA2}), 0)
            self.assertEqual(case_counts(conn)['pending'], 1)

    def test_different_sources_have_different_case_ids(self):
        other = candidate('admission')
        self.assertNotEqual(build_case_id(self.c.article.source, self.c.article.url,
                         self.c.attachment.url, SHA1),
                         build_case_id(other.article.source, other.article.url,
                         other.attachment.url, SHA1))

    def test_invalid_digest_is_rejected(self):
        with self.assertRaises(ValueError):
            self.record(sha='not-a-real-hash')
        with connect(self.db_path) as conn:
            self.assertEqual(case_counts(conn)['pending'], 0)

    def test_non_review_status_is_rejected(self):
        with self.assertRaises(ValueError):
            self.record(status='unchanged')

    def test_csv_export_neutralizes_formulas(self):
        bad = candidate()
        bad_attach = Attachment(1, 'PDF', bad.attachment.url, '=SUM(A1:A2).pdf')
        with connect(self.db_path) as conn:
            upsert_case(conn, article=bad.article, attachment=bad_attach,
                        audit={'status': 'new_unregistered', 'sha256': SHA1})
            n = export_csv(conn, Path(self.temp.name) / 'review.csv', 'pending')
            self.assertEqual(n, 1)
        with (Path(self.temp.name) / 'review.csv').open(encoding='utf-8-sig', newline='') as f:
            rows = list(csv.DictReader(f))
        self.assertTrue(rows[0]['file_name'].startswith("'="))

    def test_no_unintended_file_writes_in_parent(self):
        self.record()
        self.assertTrue(self.db_path.exists())
        self.assertFalse((Path(self.temp.name) / 'rotation_state.json').exists())

    def test_invalid_case_id_does_not_change(self):
        self.record()
        with connect(self.db_path) as conn:
            with self.assertRaises(ValueError):
                change_status(conn, 'bad', 'reviewed')

    def test_manual_reopen(self):
        case_id, _ = self.record()
        with connect(self.db_path) as conn:
            self.assertTrue(change_status(conn, case_id, 'dismissed'))
            self.assertTrue(change_status(conn, case_id, 'pending'))
            self.assertEqual(case_counts(conn)['pending'], 1)


class ReviewOpsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.files = [candidate('main', i+1) for i in range(3)]

    def invoke(self, *args, auditor=None, discover=None):
        capture = io.StringIO()
        with contextlib.redirect_stdout(capture), contextlib.redirect_stderr(capture):
            result = run(['--source', 'main', '--output-dir', str(self.path),
                          '--max-downloads-per-source', '2', *args],
                         auditor=auditor or (lambda a, b: {'status': 'new_unregistered', 'sha256': SHA1}),
                         discover=discover or fake_discovery(self.files), sleeper=lambda x: None)
        return result, capture.getvalue()

    def test_preview_does_not_create_inbox(self):
        rc, output = self.invoke()
        self.assertEqual(rc, 0)
        self.assertFalse((self.path/'review_inbox.sqlite3').exists())
        self.assertIn('PREVIEW', output)

    def test_audit_persists_two_candidates(self):
        rc, output = self.invoke('--audit')
        self.assertEqual(rc, 0, output)
        with connect(self.path/'review_inbox.sqlite3') as conn:
            self.assertEqual(case_counts(conn)['pending'], 2)
        self.assertIn('REVIEW_INBOX', output)

    def test_rotation_persists_next_candidate(self):
        self.invoke('--audit')
        rc, output = self.invoke('--audit')
        self.assertEqual(rc, 0, output)
        with connect(self.path/'review_inbox.sqlite3') as conn:
            self.assertEqual(case_counts(conn)['pending'], 3)
            ids = [row['file_name'] for row in fetch_rows(conn, 'pending')]
            self.assertIn('File 3.pdf', ids)

    def test_unverified_result_causes_error(self):
        rc, output = self.invoke('--audit', auditor=lambda a,b: {'status':'new_unregistered'})
        self.assertEqual(rc, 1)
        self.assertIn('AUDIT_ERROR', output)
        with connect(self.path/'review_inbox.sqlite3') as conn:
            self.assertEqual(case_counts(conn)['pending'], 0)

    def test_audit_unchanged_does_not_create_cases(self):
        rc, output = self.invoke('--audit', auditor=lambda a,b: {'status':'unchanged','sha256': SHA1})
        self.assertEqual(rc, 0, output)
        with connect(self.path/'review_inbox.sqlite3') as conn:
            self.assertEqual(case_counts(conn)['pending'], 0)

    def test_audit_existing_resolves_when_now_unchanged(self):
        self.invoke('--audit')
        rc, output = self.invoke('--audit', auditor=lambda a,b: {'status':'unchanged','sha256':SHA1})
        self.assertEqual(rc, 0, output)
        with connect(self.path/'review_inbox.sqlite3') as conn:
            # Second batch visits File3 and File1; File1 should resolve.
            self.assertEqual(case_counts(conn)['resolved'], 1)
            self.assertEqual(case_counts(conn)['pending'], 1)

    def test_no_pg_imports_needed_for_mocked_audit(self):
        # Test exists to document that fake audit never writes to PostgreSQL.
        rc, _ = self.invoke('--audit')
        self.assertEqual(rc, 0)
        self.assertFalse((self.path / 'documents').exists())


if __name__ == '__main__':
    unittest.main()
