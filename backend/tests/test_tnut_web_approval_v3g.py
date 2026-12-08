"""Offline tests; no TNUT HTTP requests or PostgreSQL required."""
from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from services.tnut_web_approvals import (
    ReviewDecisionError, approval_db, approve_ingest,
    claim_approved, finish_approval, get_approval, list_approvals,
    retry_failed,
)
from services.tnut_web_approved_ingest import (
    ApprovalBlocked, process_approved_once, verify_approved_case,
)
from services.tnut_web_ingest import Article, Attachment
from services.tnut_web_review_queue import upsert_case

DATA = b"%PDF-1.4\nTEST FIXTURE ONLY\n%%EOF\n"
SHA = hashlib.sha256(DATA).hexdigest()
A_URL = "https://admission.tnut.edu.vn/thong-bao/tai-lieu-test"
F_URL = "https://admission.tnut.edu.vn/uploads/test.pdf"


def fixture_article():
    attachment = Attachment(1, "PDF", F_URL, "test.pdf")
    article = Article("admission", A_URL, "Public admissions guide", 200, (attachment,))
    return article, attachment


class ApprovalTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.path = Path(td.name) / "review.sqlite3"
        article, attachment = fixture_article()
        with approval_db(self.path) as db:
            self.id, created = upsert_case(db, article=article, attachment=attachment,
                                           audit={"status": "new_unregistered", "sha256": SHA})
        self.assertTrue(created)

    def approve(self):
        with approval_db(self.path) as db:
            return approve_ingest(db, self.id, "test-admin", "Checked public PDF; no student information")

    def test_approval_creates_distinct_authorization(self):
        decision = self.approve()
        self.assertEqual(decision["state"], "approved")
        self.assertEqual(decision["expected_sha256"], SHA)
        with approval_db(self.path) as db:
            self.assertEqual(len(list_approvals(db)), 1)
            row = db.execute("SELECT review_status FROM review_cases WHERE case_id=?", (self.id,)).fetchone()
            self.assertEqual(row[0], "reviewed")

    def test_cannot_approve_same_case_twice(self):
        self.approve()
        with approval_db(self.path) as db:
            with self.assertRaises(ReviewDecisionError):
                approve_ingest(db, self.id, "test-admin", "Checked public PDF and validated original")

    def test_changed_version_not_approved_by_new_ingest(self):
        with approval_db(self.path) as db:
            db.execute("UPDATE review_cases SET detection_kind='changed_requires_review' WHERE case_id=?", (self.id,))
            db.commit()
            with self.assertRaises(ReviewDecisionError):
                approve_ingest(db, self.id, "test-admin", "Reviewed public file and scope of data")

    def test_claim_once_and_finish(self):
        self.approve()
        with approval_db(self.path) as db:
            claim = claim_approved(db)
            self.assertEqual(claim["case"]["case_id"], self.id)
            self.assertIsNone(claim_approved(db))
            finish_approval(db, self.id, state="queued", document_id="test-doc", outcome="queued")
            self.assertEqual(get_approval(db, self.id)["state"], "queued")

    def test_failed_retry_is_explicit(self):
        self.approve()
        with approval_db(self.path) as db:
            self.assertIsNotNone(claim_approved(db))
            finish_approval(db, self.id, state="failed", error="network failure")
            self.assertEqual(retry_failed(db, self.id)["state"], "approved")

    def test_sha_change_blocks_ingest_without_persist(self):
        self.approve()
        article, attachment = fixture_article()
        invoked = []

        def inspector(source, url):
            self.assertEqual(source, "admission")
            self.assertEqual(url, A_URL)
            return article, "unused HTML"

        def downloader(a, source, file_path):
            file_path.write_bytes(b"%PDF-1.4\nMODIFIED\n")
            return file_path.stat().st_size, hashlib.sha256(file_path.read_bytes()).hexdigest()

        def persist(*args):
            invoked.append(True)
            return "queued", "new-doc"

        result = process_approved_once(db_path=self.path, inspector=inspector,
                                        downloader=downloader, persist=persist)
        self.assertEqual(result["state"], "blocked")
        self.assertFalse(invoked)
        with approval_db(self.path) as db:
            self.assertEqual(get_approval(db, self.id)["state"], "blocked")

    def test_good_file_is_queued_inactive_by_persist_adapter(self):
        self.approve()
        article, attachment = fixture_article()
        invoked = []

        def downloader(a, source, file_path):
            file_path.write_bytes(DATA)
            return len(DATA), SHA

        def persist(a, f, path, size, sha):
            invoked.append((size, sha, path.exists()))
            return "queued", "doc-uuid"

        result = process_approved_once(db_path=self.path,
                inspector=lambda *args: (article, "html"), downloader=downloader,
                persist=persist)
        self.assertEqual(result["state"], "queued")
        self.assertEqual(result["document_id"], "doc-uuid")
        self.assertEqual(invoked, [(len(DATA), SHA, True)])

    def test_missing_attachment_blocks(self):
        self.approve()
        article, _ = fixture_article()
        result = process_approved_once(db_path=self.path,
                inspector=lambda *args: (Article(article.source, article.url, article.title, 0, ()), "html"),
                downloader=lambda *args: self.fail("should not download"),
                persist=lambda *args: self.fail("should not persist"))
        self.assertEqual(result["state"], "blocked")

    def test_case_requires_substantive_note(self):
        with approval_db(self.path) as db:
            with self.assertRaises(ReviewDecisionError):
                approve_ingest(db, self.id, "admin", "ok")

    def test_approval_cannot_happen_after_dismissal(self):
        with approval_db(self.path) as db:
            db.execute("UPDATE review_cases SET review_status='dismissed' WHERE case_id=?", (self.id,))
            db.commit()
            with self.assertRaises(ReviewDecisionError):
                approve_ingest(db, self.id, "admin", "Reviewed original document carefully")


if __name__ == "__main__":
    unittest.main()
