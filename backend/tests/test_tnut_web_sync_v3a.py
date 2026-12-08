"""Offline unit tests: no web traffic and no PostgreSQL writes."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from services.tnut_web_ingest import Article, Attachment
from services.tnut_web_sync import (
    Candidate, SyncSummary, build_parser, discover_candidates, import_candidates,
    main, validate_limits,
)

A_URL = "https://admission.tnut.edu.vn/thong-bao/tai-lieu-huong-dan-su-dung-cong-thong-tin-dang-ky-xet-tuyen"
M_URL = "https://tnut.edu.vn/chuong-trinh-dao-tao-tu-xa-ky-thuat-xay-dung-dz15179.html"
F1 = Attachment(1, "PDF", "https://admission.tnut.edu.vn/uploads/a.pdf", "a.pdf")
F2 = Attachment(2, "DOCX", "https://admission.tnut.edu.vn/uploads/b.docx", "b.docx")
F3 = Attachment(3, "PDF", "https://admission.tnut.edu.vn/uploads/c.pdf", "c.pdf")
ARTICLE = Article("admission", A_URL, "Hướng dẫn đăng ký tuyển sinh TNUT", 200, (F1, F2, F3))
MAIN_ARTICLE = Article("main", M_URL, "Chương trình đào tạo", 0,
                       (Attachment(1, "PDF", "https://tnut.edu.vn/uploads/a.pdf", "a.pdf"),))


def preview(article=ARTICLE, title=None):
    return SimpleNamespace(title=title or article.title, url=article.url)


def fake_crawl(articles=None, pages=4, sensitive=0, errors=None):
    return SimpleNamespace(articles=articles if articles is not None else [preview()],
                           pages_fetched=pages, skipped_sensitive=sensitive,
                           errors=errors or [])


def args(*extra):
    return build_parser().parse_args(list(extra))


class SyncTests(unittest.TestCase):
    def test_default_is_preview_only(self):
        with patch("services.tnut_web_sync.crawl", return_value=fake_crawl()), \
             patch("services.tnut_web_sync.inspect_article", return_value=(ARTICLE, "<html></html>")), \
             patch("services.tnut_web_sync.download_file", side_effect=AssertionError("download forbidden")), \
             patch("services.tnut_web_sync.ingest_attachment", side_effect=AssertionError("DB forbidden")):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["--source", "admission"]), 0)
            self.assertIn("DRY_RUN_ONLY", out.getvalue())
            self.assertIn("files_selected", out.getvalue())

    def test_three_files_selected(self):
        summ = SyncSummary("admission")
        with patch("services.tnut_web_sync.crawl", return_value=fake_crawl()), \
             patch("services.tnut_web_sync.inspect_article", return_value=(ARTICLE, "")):
            with redirect_stdout(io.StringIO()):
                found = discover_candidates("admission", args(), summ, client=object())
        self.assertEqual(len(found), 3)
        self.assertEqual(summ.files_found, 3)

    def test_limit_files_per_article(self):
        summ = SyncSummary("admission")
        with patch("services.tnut_web_sync.crawl", return_value=fake_crawl()), \
             patch("services.tnut_web_sync.inspect_article", return_value=(ARTICLE, "")):
            with redirect_stdout(io.StringIO()):
                found = discover_candidates("admission", args("--max-files-per-article", "1"), summ, client=object())
        self.assertEqual([candidate.attachment.index for candidate in found], [1])

    def test_sensitive_preview_not_fetched_and_title_hidden(self):
        summ = SyncSummary("admission")
        with patch("services.tnut_web_sync.crawl",
                   return_value=fake_crawl([preview(title="Danh sách sinh viên trúng tuyển")])) , \
             patch("services.tnut_web_sync.inspect_article", side_effect=AssertionError("Should skip")):
            output = io.StringIO()
            with redirect_stdout(output):
                found = discover_candidates("admission", args(), summ, client=object())
        self.assertFalse(found)
        self.assertEqual(summ.sensitive_skipped, 1)
        self.assertNotIn("sinh viên trúng tuyển", output.getvalue())

    def test_detail_sensitive_candidate_skipped(self):
        summ = SyncSummary("admission")
        with patch("services.tnut_web_sync.crawl", return_value=fake_crawl()), \
             patch("services.tnut_web_sync.inspect_article",
                   side_effect=ValueError("Potential personal-data listing: article excluded")):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(discover_candidates("admission", args(), summ, client=object()), [])
        self.assertEqual(summ.sensitive_skipped, 1)
        self.assertEqual(summ.error_count, 0)

    def test_no_files_does_not_queue_html(self):
        summ = SyncSummary("admission")
        empty = Article("admission", A_URL, "Hướng dẫn công khai", 550, ())
        with patch("services.tnut_web_sync.crawl", return_value=fake_crawl()), \
             patch("services.tnut_web_sync.inspect_article", return_value=(empty, "")):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(discover_candidates("admission", args(), summ, client=object()), [])
        self.assertEqual(summ.skipped_no_supported_files, 1)

    def test_import_requires_review_acknowledgment(self):
        with redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                main(["--import-new"])
        self.assertEqual(caught.exception.code, 2)

    def test_reject_limits(self):
        for switches in (
            ("--max-pages", "99"), ("--max-articles", "0"),
            ("--max-files-per-article", "20"), ("--max-downloads", "9"),
            ("--max-imports", "4"), ("--max-imports", "3", "--max-downloads", "2"),
        ):
            with self.subTest(switches=switches):
                with self.assertRaises(ValueError):
                    validate_limits(args(*switches))

    def test_queues_at_most_one_in_batch(self):
        summ = SyncSummary("admission")
        candidates = [Candidate(ARTICLE, F1), Candidate(ARTICLE, F2), Candidate(ARTICLE, F3)]
        with patch("services.tnut_web_sync.time.sleep"), \
             patch("services.tnut_web_sync.download_file", return_value=(15, "abcdef")), \
             patch("services.tnut_web_sync.ingest_attachment", return_value=("uuid", "queued")) as db:
            with redirect_stdout(io.StringIO()):
                import_candidates(candidates, args("--import-new", "--max-imports", "1"), summ)
        self.assertEqual(summ.queued, 1)
        self.assertEqual(summ.downloads_attempted, 1)
        self.assertEqual(db.call_count, 1)

    def test_duplicate_then_new_file(self):
        summ = SyncSummary("admission")
        with patch("services.tnut_web_sync.time.sleep"), \
             patch("services.tnut_web_sync.download_file", return_value=(15, "abcdef")), \
             patch("services.tnut_web_sync.ingest_attachment",
                   side_effect=[("old", "duplicate_bytes"), ("new", "queued")]):
            with redirect_stdout(io.StringIO()):
                import_candidates([Candidate(ARTICLE, F1), Candidate(ARTICLE, F2)],
                                  args("--import-new", "--max-imports", "1", "--max-downloads", "2"), summ)
        self.assertEqual((summ.duplicate_bytes, summ.queued, summ.downloads_attempted), (1, 1, 2))

    def test_changed_file_requires_review(self):
        summ = SyncSummary("admission")
        with patch("services.tnut_web_sync.download_file", return_value=(5, "abcdef")), \
             patch("services.tnut_web_sync.ingest_attachment",
                   return_value=("old", "changed_requires_review")):
            with redirect_stdout(io.StringIO()):
                import_candidates([Candidate(ARTICLE, F1)], args("--import-new"), summ)
        self.assertEqual(summ.changed_requires_review, 1)
        self.assertEqual(summ.queued, 0)

    def test_import_failure_does_not_queue(self):
        summ = SyncSummary("admission")
        with patch("services.tnut_web_sync.download_file", side_effect=ValueError("Invalid PDF")), \
             patch("services.tnut_web_sync.ingest_attachment", side_effect=AssertionError("No DB")):
            with redirect_stdout(io.StringIO()):
                import_candidates([Candidate(ARTICLE, F1)], args("--import-new"), summ)
        self.assertEqual(summ.error_count, 1)
        self.assertEqual(summ.queued, 0)

    def test_both_sources_share_global_budget(self):
        def discover(source, _args, summ):
            summ.html_pages = 1
            if source == "admission":
                return [Candidate(ARTICLE, F1)]
            return [Candidate(MAIN_ARTICLE, MAIN_ARTICLE.attachments[0])]
        with patch("services.tnut_web_sync.discover_candidates", side_effect=discover), \
             patch("services.tnut_web_sync.download_file", return_value=(7, "abcdef")), \
             patch("services.tnut_web_sync.ingest_attachment", return_value=("new", "queued")) as imported:
            with redirect_stdout(io.StringIO()):
                rc = main(["--source", "both", "--import-new", "--accept-inactive-review",
                           "--max-imports", "1", "--max-downloads", "2"])
        self.assertEqual(rc, 0)
        self.assertEqual(imported.call_count, 1)

    def test_report_contains_counts(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "report.json"
            with patch("services.tnut_web_sync.crawl", return_value=fake_crawl()), \
                 patch("services.tnut_web_sync.inspect_article", return_value=(ARTICLE, "")):
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["--report", str(output)]), 0)
            report = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(report[0]["files_found"], 3)
            self.assertEqual(report[0]["queued"], 0)

    def test_empty_discovery_is_nonzero(self):
        with patch("services.tnut_web_sync.crawl", return_value=fake_crawl([], pages=0)):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main([]), 1)

    def test_crawl_warnings_make_nonzero(self):
        with patch("services.tnut_web_sync.crawl", return_value=fake_crawl([], pages=1, errors=["HTTP fail"])):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main([]), 1)


if __name__ == "__main__":
    unittest.main()
