"""Offline v3b.1 tests: no site requests and no production PostgreSQL."""
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.orm import Session

from services.tnut_web_ingest import Article, Attachment
from services.tnut_web_registry import (
    articles, attachments, choose_existing, load_history, main,
    matching_existing_documents, metadata, register_existing,
    validate_entry, version_decision, versions,
)

MAIN_URL = "https://tnut.edu.vn/chuong-trinh-dao-tao-tu-xa-ky-thuat-xay-dung-dz15179.html"
ADM_URL = "https://admission.tnut.edu.vn/thong-bao/tai-lieu-huong-dan-su-dung-cong-thong-tin-dang-ky-xet-tuyen"
F1 = Attachment(1, "PDF", "https://tnut.edu.vn/uploads/art/files/202406/15179/a.pdf", "a.pdf")
F2 = Attachment(2, "PDF", "https://tnut.edu.vn/uploads/art/files/202406/15179/b.pdf", "b.pdf")
ARTICLE = Article("main", MAIN_URL, "Chương trình đào tạo xây dựng", 0, (F1, F2))
ADM_FILE = Attachment(1, "DOCX", "https://admission.tnut.edu.vn/uploads/a.docx", "a.docx")
ADM_ARTICLE = Article("admission", ADM_URL, "Hướng dẫn xét tuyển", 200, (ADM_FILE,))
SHA1, SHA2 = "a" * 64, "b" * 64


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.engine = sa.create_engine("sqlite+pysqlite:///:memory:")
        document = sa.Table("documents", metadata,
                            sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
                            extend_existing=True)
        metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.document = uuid4()
        self.db.execute(document.insert().values(id=self.document))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_first_registration(self):
        result = register_existing(self.db, ARTICLE, F1, SHA1, 123, self.document)
        self.db.commit()
        self.assertEqual(result, "registered")
        self.assertEqual(len(load_history(self.db, "main", MAIN_URL, F1.url)), 1)
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(articles)), 1)
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(attachments)), 1)

    def test_idempotent_same_bytes(self):
        self.assertEqual(register_existing(self.db, ARTICLE, F1, SHA1, 123, self.document), "registered")
        self.assertEqual(register_existing(self.db, ARTICLE, F1, SHA1, 123, self.document), "unchanged")
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(versions)), 1)

    def test_changed_fails_closed(self):
        register_existing(self.db, ARTICLE, F1, SHA1, 123, self.document)
        self.assertEqual(register_existing(self.db, ARTICLE, F1, SHA2, 123, self.document),
                         "changed_requires_review")
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(versions)), 1)
        self.assertEqual(load_history(self.db, "main", MAIN_URL, F1.url)[0].sha256, SHA1)

    def test_two_attachments_one_article(self):
        register_existing(self.db, ARTICLE, F1, SHA1, 123, self.document)
        register_existing(self.db, ARTICLE, F2, SHA2, 456, self.document)
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(articles)), 1)
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(attachments)), 2)
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(versions)), 2)

    def test_cross_source_can_refer_to_same_document(self):
        register_existing(self.db, ARTICLE, F1, SHA1, 123, self.document)
        register_existing(self.db, ADM_ARTICLE, ADM_FILE, SHA1, 123, self.document)
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(versions)), 2)
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(articles)), 2)

    def test_versions_do_not_change_document_status(self):
        register_existing(self.db, ARTICLE, F1, SHA1, 123, self.document)
        # No additional document rows created during registry backfill.
        self.assertEqual(self.db.scalar(sa.text("SELECT count(*) FROM documents")), 1)

    def test_reject_wrong_attachment_membership(self):
        wrong = Attachment(1, "PDF", "https://tnut.edu.vn/uploads/other.pdf", "other.pdf")
        with self.assertRaises(ValueError):
            validate_entry(ARTICLE, wrong, SHA1, 100)

    def test_reject_invalid_digest(self):
        with self.assertRaises(ValueError):
            validate_entry(ARTICLE, F1, "xyz", 100)

    def test_reject_oversized_file(self):
        with self.assertRaises(ValueError):
            validate_entry(ARTICLE, F1, SHA1, 21 * 1024 * 1024)

    def test_reject_http_file(self):
        wrong = Attachment(1, "PDF", "http://tnut.edu.vn/a.pdf", "a.pdf")
        article = Article("main", MAIN_URL, "A", 0, (wrong,))
        with self.assertRaises(ValueError):
            validate_entry(article, wrong, SHA1, 100)

    def test_reject_file_kind_mismatch(self):
        wrong = Attachment(1, "DOCX", F1.url, "a.pdf")
        article = Article("main", MAIN_URL, "A", 0, (wrong,))
        with self.assertRaises(ValueError):
            validate_entry(article, wrong, SHA1, 100)

    def test_version_decision_all_paths(self):
        self.assertEqual(version_decision([], SHA1), "unregistered")
        self.assertEqual(version_decision([SHA1], SHA1), "unchanged")
        self.assertEqual(version_decision([SHA1], SHA2), "changed_requires_review")
        self.assertEqual(version_decision([SHA1, SHA2], SHA1), "historical_duplicate")
        with self.assertRaises(ValueError):
            version_decision([], "wrong")

    def test_choose_prefers_article_url(self):
        first = SimpleNamespace(id=uuid4(), source_url="https://tnut.edu.vn/another.html")
        local = SimpleNamespace(id=uuid4(), source_url=MAIN_URL)
        chosen, reason = choose_existing([first, local], MAIN_URL)
        self.assertEqual(chosen.id, local.id)
        self.assertEqual(reason, "matched_same_article")

    def test_choose_cross_source(self):
        one = SimpleNamespace(id=self.document, source_url="https://admission.tnut.edu.vn/x")
        chosen, reason = choose_existing([one], MAIN_URL)
        self.assertEqual((chosen.id, reason), (self.document, "matched_cross_source"))

    def test_choose_ambiguous(self):
        one = SimpleNamespace(id=uuid4(), source_url=MAIN_URL)
        two = SimpleNamespace(id=uuid4(), source_url=MAIN_URL)
        chosen, reason = choose_existing([one, two], MAIN_URL)
        self.assertIsNone(chosen)
        self.assertEqual(reason, "ambiguous_same_hash")

    def test_choose_not_imported(self):
        self.assertEqual(choose_existing([], MAIN_URL), (None, "not_imported"))

    def test_default_cli_no_download_or_db(self):
        with patch("services.tnut_web_registry.inspect_article", return_value=(ARTICLE, "")), \
             patch("services.tnut_web_registry.download_file", side_effect=AssertionError("no file")), \
             patch("services.tnut_web_registry._probe_one", side_effect=AssertionError("no db")):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(["--source", "main", "--article-url", MAIN_URL]), 0)
            self.assertIn("DRY_RUN_ONLY", output.getvalue())

    def test_probe_and_backfill_are_distinct(self):
        with patch("services.tnut_web_registry.inspect_article", return_value=(ARTICLE, "")), \
             patch("services.tnut_web_registry._probe_one", return_value="match_found") as probe:
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["--source", "main", "--article-url", MAIN_URL,
                                       "--probe", "--max-files", "1"]), 0)
            self.assertEqual(probe.call_args.kwargs["write"], False)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["--source", "main", "--article-url", MAIN_URL,
                                       "--backfill", "--max-files", "1"]), 0)
            self.assertEqual(probe.call_args.kwargs["write"], True)

    def test_probes_error_propagates_nonzero(self):
        with patch("services.tnut_web_registry.inspect_article", return_value=(ARTICLE, "")), \
             patch("services.tnut_web_registry._probe_one", side_effect=ValueError("bad file")):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["--source", "main", "--article-url", MAIN_URL,
                                       "--probe", "--max-files", "1"]), 1)

    def test_schema_unique_constraints(self):
        register_existing(self.db, ARTICLE, F1, SHA1, 123, self.document)
        with self.assertRaises(sa.exc.IntegrityError):
            self.db.execute(versions.insert().values(
                id=uuid4(), attachment_id=self.db.scalar(sa.select(attachments.c.id)),
                document_id=self.document, version_no=1, sha256=SHA2, file_bytes=100))
        self.db.rollback()


if __name__ == "__main__":
    unittest.main()
