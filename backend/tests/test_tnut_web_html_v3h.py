"""v3h offline tests: HTML-only detection, exact-SHA approval, no implicit publication."""
from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from services.tnut_web_ingest import Article, Attachment
from services.tnut_web_sync import Candidate
from services.tnut_web_html_ops import (audit_html_case, html_preview_candidates,
                                        run as html_run)
from services.tnut_web_review_queue import connect, upsert_case, case_counts
from services.tnut_web_approvals import approval_db, approve_ingest
from services.tnut_web_approved_ingest import (verify_approved_case, ApprovalBlocked,
                                               process_approved_once)
from services.document_parser import extract_pages, extract_chunks

SOURCE = 'admission'
URL_A = 'https://admission.tnut.edu.vn/thong-bao/bai-viet-test-1'
URL_B = 'https://admission.tnut.edu.vn/thong-bao/bai-viet-test-2'
TEXT = ('Đây là thông tin tuyển sinh công khai của nhà trường. ' * 7).strip()
SHA = hashlib.sha256(TEXT.encode('utf-8')).hexdigest()


def candidate(url=URL_A):
    article = Article(SOURCE, url, 'Bài viết công khai', 300, ())
    return Candidate(article, Attachment(1, 'HTML', url, 'HTML: Bài viết công khai'))


class HtmlPipelineTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.db_path = self.folder / 'review_inbox.sqlite3'

    def create_case(self, text=TEXT, url=URL_A):
        item = candidate(url)
        with approval_db(self.db_path) as db:
            case_id, created = upsert_case(db, article=item.article, attachment=item.attachment,
                 audit={'status': 'new_unregistered', 'sha256': hashlib.sha256(text.encode()).hexdigest()})
        self.assertTrue(created)
        return case_id

    def test_html_evidence_upsert_and_repeat(self):
        c = candidate()
        with connect(self.db_path) as db:
            case, new = upsert_case(db, article=c.article, attachment=c.attachment,
                                    audit={'status':'new_unregistered', 'sha256': SHA})
            self.assertTrue(new)
            identical, new = upsert_case(db, article=c.article, attachment=c.attachment,
                                    audit={'status':'new_unregistered', 'sha256': SHA})
            self.assertEqual(identical, case)
            self.assertFalse(new)
            self.assertEqual(case_counts(db)['pending'], 1)
            self.assertEqual(db.execute('SELECT seen_count FROM review_cases').fetchone()[0], 2)

    def test_approved_html_inbox(self):
        case_id = self.create_case()
        with approval_db(self.db_path) as db:
            approval = approve_ingest(db, case_id, 'test-admin', 'Reviewed public HTML article with no private records')
            self.assertEqual(approval['state'], 'approved')
            self.assertEqual(approval['expected_sha256'], SHA)

    def test_html_approve_rejects_changed_version(self):
        case_id = self.create_case()
        with approval_db(self.db_path) as db:
            db.execute("UPDATE review_cases SET detection_kind='changed_requires_review'")
            db.commit()
            from services.tnut_web_approvals import ReviewDecisionError
            with self.assertRaises(ReviewDecisionError):
                approve_ingest(db, case_id, 'test-admin', 'Reviewed changed HTML version')

    def test_verify_exact_snapshot(self):
        case_id = self.create_case()
        case = {'source': SOURCE, 'article_url': URL_A, 'attachment_url': URL_A,
                'file_kind': 'html', 'detection_kind': 'new_unregistered', 'sha256': SHA}
        approval = {'expected_sha256': SHA}
        article = candidate().article
        with patch('services.tnut_web_approved_ingest.extract_html_preview', return_value=TEXT):
            path = self.folder / 'snapshot.txt'
            a, att, size, sha = verify_approved_case(case, approval, temp_path=path,
                                 inspector=lambda *_: (article, '<article>test</article>'))
        self.assertEqual(a, article)
        self.assertEqual(att.kind, 'HTML')
        self.assertEqual(path.read_text(encoding='utf-8'), TEXT)
        self.assertEqual(sha, SHA)
        self.assertEqual(size, len(TEXT.encode('utf-8')))

    def test_changed_html_digest_blocks_before_storage(self):
        case = {'source': SOURCE, 'article_url': URL_A, 'attachment_url': URL_A,
                'file_kind': 'html', 'detection_kind': 'new_unregistered', 'sha256': SHA}
        with patch('services.tnut_web_approved_ingest.extract_html_preview', return_value=TEXT + ' new'):
            with self.assertRaisesRegex(ApprovalBlocked, 'changed'):
                verify_approved_case(case, {'expected_sha256': SHA},
                     temp_path=self.folder/'blocked.txt', inspector=lambda *_: (candidate().article, 'html'))
        self.assertFalse((self.folder/'blocked.txt').exists())

    def test_added_attachment_blocks_html_ingest(self):
        case = {'source': SOURCE, 'article_url': URL_A, 'attachment_url': URL_A,
                'file_kind': 'html', 'detection_kind': 'new_unregistered', 'sha256': SHA}
        article = Article(SOURCE, URL_A, 'title', 200,
                (Attachment(1, 'PDF', 'https://admission.tnut.edu.vn/uploads/test.pdf','test.pdf'),))
        with self.assertRaisesRegex(ApprovalBlocked, 'attachments'):
            verify_approved_case(case, {'expected_sha256': SHA},
                temp_path=self.folder/'blocked.txt', inspector=lambda *_: (article, 'html'))

    def test_changed_attachment_url_blocks(self):
        case = {'source': SOURCE, 'article_url': URL_A, 'attachment_url': URL_B,
                'file_kind': 'html', 'detection_kind': 'new_unregistered', 'sha256': SHA}
        with self.assertRaises(ApprovalBlocked):
            verify_approved_case(case, {'expected_sha256': SHA},
                temp_path=self.folder/'blocked.txt', inspector=lambda *_: self.fail('should not fetch'))

    def test_process_html_uses_html_persist_only(self):
        case_id = self.create_case()
        with approval_db(self.db_path) as db:
            approve_ingest(db, case_id, 'test-admin', 'Checked original article, scope and content')
        called = []
        def persist_html(article, attachment, path, size, sha):
            called.append((attachment.kind, size, sha, path.read_text(encoding='utf-8')))
            return 'queued', 'text-document-id'
        with patch('services.tnut_web_approved_ingest.extract_html_preview', return_value=TEXT):
            result = process_approved_once(db_path=self.db_path,
                    inspector=lambda *_: (candidate().article, 'html'),
                    downloader=lambda *_: self.fail('binary downloader must not run'),
                    persist=lambda *_: self.fail('binary persist must not run'),
                    persist_html=persist_html)
        self.assertEqual(result['state'], 'queued')
        self.assertEqual(called, [('HTML',len(TEXT.encode()), SHA, TEXT)])

    def test_text_chunking(self):
        path = self.folder/'example.txt'
        path.write_text(TEXT, encoding='utf-8')
        self.assertEqual(extract_pages(path, 'text'), [(None, TEXT)])
        chunks = extract_chunks(path, 'text')
        self.assertTrue(chunks)
        self.assertIn('tuyển sinh', chunks[0].content)

    def test_malformed_text_snapshot_rejected(self):
        path = self.folder/'not-utf8.txt'
        path.write_bytes(b'\xff')
        with self.assertRaises(UnicodeError):
            extract_pages(path, 'text')

    def test_html_only_filters_attachments(self):
        class P:
            def __init__(self, url, attachments=(), possible=0):
                self.url=url;self.title='public title';self.main_text_chars=300
                self.attachments=attachments;self.possible_attachments=possible
        fake = type('Crawl', (), {'articles':[P(URL_A), P(URL_B, [{'type':'PDF','url':'https://a/b.pdf'}]),
                                 P(URL_B, (), 1)], 'pages_fetched':4, 'errors':[]})()
        rows, pages, errors = html_preview_candidates(SOURCE, max_pages=10, max_articles=8,
                                     crawler=lambda *_a, **_k: fake)
        self.assertEqual([c.article.url for c in rows], [URL_A])
        self.assertEqual((pages,errors), (4,0))

    def test_html_case_rechecks_extraction(self):
        c = candidate()
        result = audit_html_case(c,
                 inspector=lambda *_: (c.article, 'example HTML'), extractor=lambda _: TEXT,
                 classifier=lambda article, text: {'status':'new_unregistered','sha256':SHA})
        self.assertEqual(result['status'], 'new_unregistered')
        self.assertEqual(result['attachment'].kind, 'HTML')

    def test_short_html_rejected(self):
        c = candidate()
        with self.assertRaisesRegex(ValueError, 'bounds'):
            audit_html_case(c, inspector=lambda *_: (c.article, 'html'),
                  extractor=lambda _: 'short', classifier=lambda *_: self.fail('no classify'))

    def test_rotating_html_audit_separate_state(self):
        def discover(*_, **__):
            return [candidate(URL_A), candidate(URL_B)], 2, 0
        def audit(c):
            return {'article':c.article,'attachment':c.attachment,
                    'status':'new_unregistered',
                    'sha256':hashlib.sha256(c.article.url.encode()).hexdigest()}
        args=['--source','admission','--max-html-per-source','1',
              '--output-dir',str(self.folder),'--audit']
        self.assertEqual(html_run(args, discover=discover, auditor=audit, sleeper=lambda *_:None), 0)
        with connect(self.db_path) as db:
            self.assertEqual(case_counts(db)['pending'], 1)
        self.assertEqual(html_run(args, discover=discover, auditor=audit, sleeper=lambda *_:None), 0)
        with connect(self.db_path) as db:
            self.assertEqual(case_counts(db)['pending'], 2)
        self.assertEqual(html_run(args, discover=discover, auditor=audit, sleeper=lambda *_:None), 0)
        with connect(self.db_path) as db:
            self.assertEqual(case_counts(db)['pending'], 2)
            counts=[r[0] for r in db.execute('SELECT seen_count FROM review_cases ORDER BY case_id')]
            self.assertEqual(sorted(counts), [1,2])
        self.assertTrue((self.folder/'html_rotation_state.json').exists())
        self.assertFalse((self.folder/'rotation_state.json').exists())

    def test_preview_does_not_modify_inbox(self):
        rc = html_run(['--source','admission','--output-dir',str(self.folder)],
                discover=lambda *_,**__: ([candidate()],1,0),
                auditor=lambda *_: self.fail('preview should not audit'))
        self.assertEqual(rc, 0)
        self.assertFalse(self.db_path.exists())

if __name__=='__main__':
    unittest.main()
