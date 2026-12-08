"""Focused offline tests of 24h activity pagination; no PostgreSQL needed."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from services.tnut_web_approvals import approval_db
from services.tnut_web_review_activity import list_activity_rows
from services.tnut_web_version_review import ensure_schema


class ActivityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = approval_db(Path(self.tmp.name) / 'inbox.sqlite3')
        self.db = self.conn.__enter__()
        ensure_schema(self.db)
        now = datetime.now(timezone.utc)
        self.now = now
        for i in range(76):
            case_id = f'{i:064x}'
            stamp = (now - timedelta(hours=2 if i < 75 else 48)).isoformat(timespec='seconds')
            self.db.execute('''INSERT INTO review_cases
                (case_id, source, article_url, attachment_url, file_name, file_kind,
                 sha256, detection_kind, first_seen_utc, last_seen_utc)
                VALUES (?,?,?,?,?,?,?,?,?,?)''',
                (case_id, 'main', 'https://tnut.edu.vn/a', 'https://tnut.edu.vn/f',
                 f'doc{i}.pdf', 'pdf', 'a'*64, 'new_unregistered', stamp, stamp))
            self.db.execute('''INSERT INTO web_ingest_approvals
                (case_id, expected_sha256, approved_by, reviewer_note, state,
                 approved_at_utc, updated_at_utc)
                VALUES (?,?,?,?,?,?,?)''',
                (case_id, 'a'*64, 'admin', 'original checked', 'approved', stamp, stamp))
        self.db.commit()

    def tearDown(self):
        self.conn.__exit__(None, None, None)
        self.tmp.cleanup()

    def test_24hour_filter(self):
        total, rows = list_activity_rows(self.db, now=self.now, hours=24)
        self.assertEqual(total, 75)
        self.assertEqual(len(rows), 30)

    def test_pagination_complete(self):
        pages = [list_activity_rows(self.db, now=self.now, hours=24, offset=x)[1]
                 for x in (0, 30, 60)]
        self.assertEqual([len(p) for p in pages], [30, 30, 15])
        self.assertEqual(len({r['case_id'] for page in pages for r in page}), 75)

    def test_kind_filter(self):
        total, rows = list_activity_rows(self.db, now=self.now, kind='version')
        self.assertEqual(total, 0)
        self.assertEqual(rows, [])

    def test_invalid_inputs(self):
        for arguments in ({'limit': 0}, {'offset': -1}, {'kind': 'invalid'}, {'hours': 0}):
            with self.assertRaises(ValueError):
                list_activity_rows(self.db, **arguments)


if __name__ == '__main__':
    unittest.main()
