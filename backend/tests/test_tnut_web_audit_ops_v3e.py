"""v3e.1 all tests offline: no website, DB or real documents."""
import argparse
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from services.tnut_web_ingest import Article, Attachment
from services.tnut_web_sync import Candidate
from services.tnut_web_audit_ops import (
    candidate_key, stable_unique, rotating_batch, evaluate_source,
    scope_key, load_state, atomic_json, exclusive_lock, validate, run,
)


def candidates(n=7, source='main'):
    items = []
    for i in range(n):
        a = Attachment(1, 'PDF', f'https://tnut.edu.vn/uploads/{source}/{i}.pdf', f'{i}.pdf')
        b = Article(source, f'https://tnut.edu.vn/sample-{source}-{i}.html', 'Test article', 0, (a,))
        items.append(Candidate(b, a))
    return items


def args(**kw):
    data = {'source': 'main', 'max_pages': 10, 'max_articles': 6,
            'max_files_per_article': 2, 'max_downloads_per_source': 2,
            'audit': True}
    data.update(kw)
    return argparse.Namespace(**data)


def discover_fixture(items, errors=0, pages=1):
    def impl(source, a, summary):
        summary.html_pages = pages
        summary.discovered_articles = len(items)
        summary.error_count = errors
        return items
    return impl


class RotationUnitTests(unittest.TestCase):
    def test_first_window(self):
        batch, c = rotating_batch(candidates(5), 2, None)
        self.assertEqual([x.attachment.name for x in batch], ['0.pdf', '1.pdf'])
        self.assertEqual(c['offset'], 2)

    def test_second_window_and_wrap(self):
        initial = candidates(5)
        first, state = rotating_batch(initial, 2, None)
        second, state = rotating_batch(initial, 2, state)
        third, state = rotating_batch(initial, 2, state)
        self.assertEqual([x.attachment.name for x in second], ['2.pdf', '3.pdf'])
        self.assertEqual([x.attachment.name for x in third], ['4.pdf', '0.pdf'])

    def test_no_overdownload_if_short(self):
        batch, cursor = rotating_batch(candidates(1), 7, None)
        self.assertEqual(len(batch), 1)
        self.assertEqual(cursor['offset'], 0)

    def test_empty_candidates(self):
        batch, cursor = rotating_batch([], 2, None)
        self.assertEqual(batch, [])
        self.assertIsNone(cursor['next_key'])

    def test_next_key_survives_reorder(self):
        original = candidates(5)
        _, cursor = rotating_batch(original, 2, None)
        moved = original[4:] + original[:4]
        batch, _ = rotating_batch(moved, 2, cursor)
        self.assertEqual(batch[0].attachment.name, '2.pdf')

    def test_deduplicates_same_article_attachment(self):
        rows = candidates(3)
        self.assertEqual(len(stable_unique(rows + [rows[0]])), 3)

    def test_separates_article_sources(self):
        a = candidates(1, 'main')[0]
        b = candidates(1, 'admission')[0]
        self.assertNotEqual(candidate_key(a), candidate_key(b))

    def test_invalid_saved_cursor_fails_soft(self):
        batch, _ = rotating_batch(candidates(3), 2, 'bad data')
        self.assertEqual(batch[0].attachment.name, '0.pdf')

    def test_scope_changes_with_caps(self):
        self.assertNotEqual(scope_key('main', args(max_articles=6)),
                            scope_key('main', args(max_articles=8)))


class ExecutionUnitTests(unittest.TestCase):
    def test_preview_no_audit_or_cursor(self):
        db_hits = []
        calls = []
        def auditor(*_):
            db_hits.append(1)
            return {'status': 'unchanged'}
        def fake_discover(s, a, summary):
            calls.append(s)
            summary.html_pages = 1
            return candidates(3, s)
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
            rc = run(['--source', 'main', '--output-dir', td],
                     auditor=auditor, discover=fake_discover)
            self.assertEqual(rc, 0)
            self.assertEqual(calls, ['main'])
            self.assertEqual(db_hits, [])
            self.assertFalse((Path(td) / 'rotation_state.json').exists())
            log = [json.loads(x) for x in (Path(td) / 'run_history.jsonl').read_text().splitlines()]
            self.assertEqual(log[0]['mode'], 'preview')

    def test_audit_rotates_between_runs(self):
        checked = []
        def auditor(article, attachment):
            checked.append(attachment.name)
            return {'status': 'unchanged'}
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
            for _ in range(3):
                self.assertEqual(run(['--audit', '--source', 'main',
                                      '--max-downloads-per-source', '2', '--output-dir', td],
                                     discover=discover_fixture(candidates(5)),
                                     auditor=auditor, sleeper=lambda x: None), 0)
            self.assertEqual(checked, ['0.pdf', '1.pdf', '2.pdf', '3.pdf', '4.pdf', '0.pdf'])
            self.assertEqual(len((Path(td)/'run_history.jsonl').read_text().splitlines()), 3)
            state = load_state(Path(td)/'rotation_state.json')
            self.assertTrue(state)

    def test_both_sources_get_independent_budgets(self):
        calls = []
        def discover(src, a, summary):
            summary.html_pages = 1
            return candidates(4, src)
        def auditor(article, attachment):
            calls.append(article.source)
            return {'status': 'unchanged'}
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(run(['--audit', '--source', 'both', '--output-dir', td],
                                 auditor=auditor, discover=discover,
                                 sleeper=lambda x: None), 0)
        self.assertEqual(calls.count('main'), 2)
        self.assertEqual(calls.count('admission'), 2)

    def test_errors_reported_and_advance(self):
        def auditor(article, attachment):
            raise ValueError('fake error')
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(run(['--audit', '--output-dir', td, '--source', 'main'],
                                 auditor=auditor, discover=discover_fixture(candidates(4)),
                                 sleeper=lambda x: None), 1)
            data = json.loads((Path(td)/'run_history.jsonl').read_text().splitlines()[0])
            self.assertEqual(data['sources'][0]['errors'], 2)
            self.assertEqual(next(iter(load_state(Path(td)/'rotation_state.json').values()))['offset'], 2)

    def test_invalid_limits(self):
        for name in ('max_pages', 'max_articles', 'max_files_per_article', 'max_downloads_per_source'):
            with self.subTest(field=name):
                kw={name: 0}
                with self.assertRaises(ValueError):
                    validate(args(**kw))

    def test_os_lock_blocks_second_process(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/'lock'
            with exclusive_lock(path):
                with self.assertRaises(RuntimeError):
                    with exclusive_lock(path):
                        pass

    def test_corrupt_state_fails_closed(self):
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            (Path(td)/'rotation_state.json').write_text('bad json')
            rc = run(['--audit', '--source', 'main', '--output-dir', td],
                     discover=discover_fixture(candidates(3)), auditor=lambda a,b:{'status':'unchanged'})
            self.assertEqual(rc, 2)

    def test_no_progress_in_zero_page_discovery(self):
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
            rc = run(['--audit', '--source', 'main', '--output-dir', td],
                     discover=discover_fixture([], pages=0),
                     auditor=lambda a,b:{'status':'unchanged'})
            self.assertEqual(rc, 1)

    def test_no_url_in_jsonl_log(self):
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
            rc = run(['--audit', '--source', 'main', '--output-dir', td],
                     discover=discover_fixture(candidates(1)),
                     auditor=lambda a,b:{'status':'new_unregistered'}, sleeper=lambda x:None)
            self.assertEqual(rc, 0)
            contents = (Path(td)/'run_history.jsonl').read_text()
            self.assertNotIn('tnut.edu.vn', contents)
            self.assertIn('new_unregistered', contents)


if __name__ == '__main__':
    unittest.main()
