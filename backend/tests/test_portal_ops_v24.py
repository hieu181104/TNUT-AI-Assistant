import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from services import portal_ops as ops


class TestPortalOpsCLI(unittest.TestCase):
    def error(self, *args):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                ops.parse_args(args)

    def test_mode_required(self):
        self.error()

    def test_sync_default_read_only(self):
        a = ops.parse_args(["--sync"])
        self.assertFalse(a.import_new)
        self.assertFalse(a.version_updates)

    def test_worker_defaults_recovery_off(self):
        a = ops.parse_args(["--worker"])
        self.assertFalse(a.recover_stale)
        self.assertEqual(a.stale_hours, 24)

    def test_reject_version_update_without_explicit_permissions(self):
        self.error("--sync", "--version-updates")
        self.error("--sync", "--import-new", "--version-updates")

    def test_reject_ingest_on_worker(self):
        self.error("--worker", "--import-new")

    def test_check_updates_requires_import_new(self):
        self.error("--sync", "--check-updates")

    def test_reject_recover_on_sync(self):
        self.error("--sync", "--recover-stale")

    def test_reject_too_short_stale(self):
        self.error("--worker", "--stale-hours", "2")

    def test_reject_high_concurrency(self):
        self.error("--worker", "--max-jobs", "100")

    def test_reject_full_crawl(self):
        self.error("--sync", "--list-pages", "33")

    def test_allow_explicit_updates(self):
        a = ops.parse_args(["--sync", "--import-new", "--check-updates", "--version-updates"])
        self.assertTrue(a.version_updates)


class TestRecoveryRules(unittest.TestCase):
    def defaults(self):
        return dict(job_status="processing", job_type="ingest", doc_status="processing",
                    doc_active=False, doc_source_type="pdf",
                    doc_url="https://portal.tnut.edu.vn/#/home/listbaiviet/tb/page/1/baivietct/-11",
                    existing_chunks=False, pdf_exists=True, error_message=None)

    def check(self, **override):
        kw = self.defaults()
        kw.update(override)
        return ops.requeue_eligibility(**kw)

    def test_eligible(self):
        self.assertEqual(self.check(), "eligible")

    def test_never_retry_failed_job(self):
        self.assertEqual(self.check(job_status="failed"), "not_processing_ingest")

    def test_never_retry_unauthorized_web_source(self):
        self.assertEqual(self.check(doc_url="https://elsewhere.example"), "not_portal_pdf")

    def test_never_retry_active_document(self):
        self.assertEqual(self.check(doc_active=True), "document_not_inactive_processing")

    def test_never_retry_when_chunks_present(self):
        self.assertEqual(self.check(existing_chunks=True), "chunks_exist")

    def test_never_retry_missing_pdf(self):
        self.assertEqual(self.check(pdf_exists=False), "pdf_missing")

    def test_never_retry_twice(self):
        self.assertEqual(self.check(error_message=ops.RECOVERY_MARKER), "already_recovered_once")


class TestLogging(unittest.TestCase):
    def test_jsonl_has_only_explicit_fields(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(ops, "LOG_DIR", Path(td)):
                ops.write_event("sync", {"status": "ok", "counts": {"queued": 2}})
                ops.write_event("sync", {"status": "ok", "counts": {"existing": 3}})
                lines = (Path(td) / "sync_runs.jsonl").read_text("utf-8").splitlines()
                self.assertEqual(len(lines), 2)
                self.assertEqual(json.loads(lines[0])["counts"], {"queued": 2})


if __name__ == "__main__":
    unittest.main()

class TestOrchestration(unittest.TestCase):
    def test_sync_passes_conservative_bounded_args(self):
        import sys
        from types import SimpleNamespace
        seen = {}
        def parse_collector(argv):
            seen["argv"] = argv
            return SimpleNamespace(max_imports=2)
        def cycle(args):
            return {"queued": args.max_imports}
        fake = SimpleNamespace(parse_args=parse_collector, run_cycle=cycle)
        with patch.dict(sys.modules, {"services.portal_auto_sync": fake}):
            result = ops.run_sync(ops.parse_args(["--sync", "--import-new"]))
        self.assertEqual(result, {"queued": 2})
        self.assertIn("--ingest", seen["argv"])
        self.assertNotIn("--version-updates", seen["argv"])

    def test_sync_forwards_html_and_office_flags(self):
        import sys
        from types import SimpleNamespace
        seen = {}
        fake = SimpleNamespace(parse_args=lambda argv: seen.setdefault("argv", argv) and SimpleNamespace(max_imports=2),
                               run_cycle=lambda args: {})
        with patch.dict(sys.modules, {"services.portal_auto_sync": fake}):
            ops.run_sync(ops.parse_args(["--sync", "--import-new", "--include-html", "--include-office"]))
        self.assertIn("--include-html", seen["argv"])
        self.assertIn("--include-office", seen["argv"])

    def test_include_flags_need_import_new(self):
        with self.assertRaises(SystemExit):
            ops.parse_args(["--sync", "--include-html"])

    def test_worker_success_and_failure_counted(self):
        import sys
        from types import SimpleNamespace
        jobs = iter(["id-1", "id-2"])
        recorded = []
        def claim():
            return next(jobs)
        def process(job_id):
            if job_id == "id-2":
                raise ValueError("bad PDF")
            return True, "passed"
        def fail(job_id, error):
            recorded.append((job_id, type(error).__name__))
        fake = SimpleNamespace(claim_job=claim, process_job=process, fail_job=fail)
        args = ops.parse_args(["--worker", "--max-jobs", "2"])
        with patch.dict(sys.modules, {"process_jobs": fake}):
            with contextlib.redirect_stdout(io.StringIO()):
                result = ops.run_worker(args)
        self.assertEqual(result["attempted_jobs"], 2)
        self.assertEqual(result["succeeded_jobs"], 1)
        self.assertEqual(result["failed_jobs"], 1)
        self.assertEqual(result["auto_published_jobs"], 1)
        self.assertEqual(recorded, [("id-2", "ValueError")])
