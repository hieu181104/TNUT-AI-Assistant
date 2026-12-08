"""Offline v3c tests: fake downloads/DB, no real website or PostgreSQL."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from services.tnut_web_ingest import Article, Attachment
from services.tnut_web_registry import VersionRow
from services.tnut_web_sync import Candidate
from services.tnut_web_audit import (
    AuditSummary, build_parser, bulk_candidates, classify_snapshot,
    main, run_audit, single_article_candidates, validate_limits,
)

URL = 'https://tnut.edu.vn/chuong-trinh-dao-tao-tu-xa-ky-thuat-xay-dung-dz15179.html'
A_URL = 'https://admission.tnut.edu.vn/thong-bao/tai-lieu-huong-dan-su-dung-cong-thong-tin-dang-ky-xet-tuyen'
F1 = Attachment(1, 'PDF', 'https://tnut.edu.vn/uploads/a.pdf', 'a.pdf')
F2 = Attachment(2, 'PDF', 'https://tnut.edu.vn/uploads/b.pdf', 'b.pdf')
ARTICLE = Article('main', URL, 'Chương trình đào tạo', 0, (F1, F2))
SHA1, SHA2 = '1' * 64, '2' * 64
DOC = uuid4()


class WebAuditTests(unittest.TestCase):
    def classify(self, history, matching=None, sha=SHA1):
        with patch('services.tnut_web_audit.load_history', return_value=history), \
             patch('services.tnut_web_audit.matching_existing_documents', return_value=matching or []) as scan:
            result = classify_snapshot(object(), ARTICLE, F1, sha, 100)
        return result, scan

    def test_unchanged(self):
        result, scan = self.classify([VersionRow(DOC, 1, SHA1, 100)])
        self.assertEqual((result['status'], result['version_no']), ('unchanged', 1))
        scan.assert_not_called()

    def test_changed_needs_review(self):
        result, scan = self.classify([VersionRow(DOC, 1, SHA1, 100)], sha=SHA2)
        self.assertEqual(result['status'], 'changed_requires_review')
        scan.assert_not_called()

    def test_historical_duplicate(self):
        rows = [VersionRow(DOC, 1, SHA1, 100), VersionRow(uuid4(), 2, SHA2, 123)]
        result, _ = self.classify(rows)
        self.assertEqual((result['status'], result['version_no']), ('historical_duplicate', 2))

    def test_unregistered_existing_same_article(self):
        result, _ = self.classify([], [SimpleNamespace(id=DOC, source_url=URL)])
        self.assertEqual((result['status'], result['match_kind']),
                         ('unregistered_existing', 'matched_same_article'))

    def test_unregistered_existing_cross_source(self):
        result, _ = self.classify([], [SimpleNamespace(id=DOC, source_url=A_URL)])
        self.assertEqual((result['status'], result['match_kind']),
                         ('unregistered_existing', 'matched_cross_source'))

    def test_new_unregistered(self):
        result, _ = self.classify([])
        self.assertEqual(result['status'], 'new_unregistered')

    def test_ambiguous_same_hash(self):
        found = [SimpleNamespace(id=uuid4(), source_url=URL),
                 SimpleNamespace(id=uuid4(), source_url=URL)]
        result, _ = self.classify([], found)
        self.assertEqual(result['status'], 'ambiguous_same_hash')

    def test_invalid_sha_refused(self):
        with self.assertRaises(ValueError):
            classify_snapshot(object(), ARTICLE, F1, 'not-hex', 10)

    def test_invalid_limits(self):
        for flags in (('--max-pages', '0'), ('--max-articles', '99'),
                      ('--max-files-per-article', '20'), ('--max-downloads', '9'),
                      ('--source', 'both', '--article-url', URL)):
            with self.subTest(flags=flags):
                with self.assertRaises(ValueError):
                    validate_limits(build_parser().parse_args(flags))

    def test_single_article_fetches_only_bounded_files(self):
        args = build_parser().parse_args(['--source', 'main', '--article-url', URL,
                                          '--max-files-per-article', '1'])
        summary = AuditSummary('main')
        with patch('services.tnut_web_audit.inspect_article', return_value=(ARTICLE, '')):
            with redirect_stdout(io.StringIO()):
                selected = single_article_candidates(args, summary)
        self.assertEqual(len(selected), 1)
        self.assertEqual(summary.html_pages, 1)

    def test_preview_is_no_download_no_db(self):
        with patch('services.tnut_web_audit.bulk_candidates', return_value=[Candidate(ARTICLE, F1)]), \
             patch('services.tnut_web_audit.run_audit', side_effect=AssertionError('must not download')):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(['--source', 'main']), 1)  # no html_pages in mocked summary
            self.assertIn('PREVIEW_ONLY', out.getvalue())

    def test_audit_limits_downloads(self):
        summary = AuditSummary('main')
        files = [Candidate(ARTICLE, F1), Candidate(ARTICLE, F2)]
        def fake(article, file):
            return {'status': 'unchanged', 'document_id': str(DOC), 'bytes': 100, 'sha256': SHA1}
        output = io.StringIO()
        with redirect_stdout(output):
            run_audit(files, 1, summary, auditor=fake, sleeper=lambda _: None)
        self.assertEqual(summary.downloads_attempted, 1)
        self.assertEqual(summary.results, {'unchanged': 1})
        self.assertIn('AUDIT_LIMIT_REACHED', output.getvalue())

    def test_audit_collects_errors(self):
        summary = AuditSummary('main')
        def fail(*args):
            raise ValueError('invalid PDF')
        with redirect_stdout(io.StringIO()):
            run_audit([Candidate(ARTICLE, F1)], 1, summary, auditor=fail)
        self.assertEqual(summary.errors, 1)
        self.assertIn('invalid PDF', summary.warnings[0])

    def test_audit_collects_multiple_statuses(self):
        summary = AuditSummary('main')
        def fake(article, attachment):
            status = 'unchanged' if attachment.index == 1 else 'changed_requires_review'
            return {'status': status, 'bytes': 100, 'sha256': SHA1}
        with redirect_stdout(io.StringIO()):
            run_audit([Candidate(ARTICLE, F1), Candidate(ARTICLE, F2)], 2, summary,
                      auditor=fake, sleeper=lambda _: None)
        self.assertEqual(summary.results['unchanged'], 1)
        self.assertEqual(summary.results['changed_requires_review'], 1)

    def test_single_article_main_preview_exit_zero(self):
        with patch('services.tnut_web_audit.inspect_article', return_value=(ARTICLE, '')):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(['--source', 'main', '--article-url', URL]), 0)

    def test_both_sources_global_budget(self):
        def discovery(args, source, summary):
            summary.html_pages = 1
            return [Candidate(ARTICLE, F1)]
        def fake_run(candidates, budget, summary):
            summary.downloads_attempted = min(len(candidates), budget)
            summary.results = {'unchanged': 1}
        with patch('services.tnut_web_audit.bulk_candidates', side_effect=discovery), \
             patch('services.tnut_web_audit.run_audit', side_effect=fake_run) as run:
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(['--source', 'both', '--audit', '--max-downloads', '1']), 0)
        self.assertEqual(run.call_count, 1)

    def test_report_local_json(self):
        with tempfile.TemporaryDirectory() as td:
            file = Path(td) / 'report.json'
            with patch('services.tnut_web_audit.inspect_article', return_value=(ARTICLE, '')):
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(main(['--source', 'main', '--article-url', URL,
                                           '--report', str(file)]), 0)
            data = json.loads(file.read_text(encoding='utf-8'))
            self.assertEqual(data[0]['selected_files'], 2)
            self.assertEqual(data[0]['downloads_attempted'], 0)

    def test_source_errors_return_nonzero(self):
        with patch('services.tnut_web_audit.inspect_article', side_effect=ValueError('source unavailable')):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(['--source', 'main', '--article-url', URL]), 1)


if __name__ == '__main__':
    unittest.main()
