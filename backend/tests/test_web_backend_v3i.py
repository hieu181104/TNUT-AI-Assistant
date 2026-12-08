"""Offline tests for v3i: version approval, SHA pin, coverage and publication contracts."""
from __future__ import annotations

import hashlib
import os
import sys
import types
import importlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from services.tnut_web_approvals import approval_db, ReviewDecisionError
from services.tnut_web_review_queue import upsert_case
from services.tnut_web_ingest import Article, Attachment
from services.tnut_web_version_review import (
    approve_version, claim_version, finish_version, get_version_approval,
    version_summary, verify_changed, ApprovalBlocked,
)
from services.tnut_web_coverage import (
    catalog_db, seed_pages, scan_source, catalog_candidates, parse_discovery,
)

A_URL = 'https://admission.tnut.edu.vn/thong-bao/chuong-trinh-test'
F_URL = 'https://admission.tnut.edu.vn/uploads/chuong-trinh-test.pdf'
DATA = b'%PDF-1.4\nfixture for v3i\n%%EOF'
SHA = hashlib.sha256(DATA).hexdigest()
OLD = hashlib.sha256(b'old verified PDF').hexdigest()
OLDID = '20b01251-a026-4772-a4ef-880959165fb8'


class VersionReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)/'test.sqlite3'
        a = Attachment(1,'PDF',F_URL,'test.pdf')
        self.article = Article('admission',A_URL,'Official public program',150,(a,))
        self.attachment = a
        with approval_db(self.path) as db:
            self.cid, _ = upsert_case(db,article=self.article,attachment=a,
                                      audit={'status':'changed_requires_review','sha256':SHA})

    def approve(self):
        with approval_db(self.path) as db:
            return approve_version(db,self.cid,'admin-test','Reviewed new PDF and prior version',
                                   baseline=(OLDID,OLD))

    def test_approval_binds_both_hashes(self):
        got = self.approve()
        self.assertEqual(got['expected_sha256'], SHA)
        self.assertEqual(got['previous_sha256'], OLD)
        self.assertEqual(got['previous_document_id'], OLDID)
        self.assertEqual(got['state'], 'approved')

    def test_duplicate_version_approval_rejected(self):
        self.approve()
        with approval_db(self.path) as db:
            with self.assertRaises(ReviewDecisionError):
                approve_version(db,self.cid,'admin-test','Reviewed original and version',baseline=(OLDID,OLD))

    def test_cannot_approve_new_case_as_version(self):
        with approval_db(self.path) as db:
            db.execute("UPDATE review_cases SET detection_kind='new_unregistered'")
            db.commit()
            with self.assertRaises(ReviewDecisionError):
                approve_version(db,self.cid,'admin-test','Reviewed public version',baseline=(OLDID,OLD))

    def test_same_sha_is_rejected(self):
        with approval_db(self.path) as db:
            with self.assertRaises(ReviewDecisionError):
                approve_version(db,self.cid,'admin-test','Reviewed old version',baseline=(OLDID,SHA))

    def test_claim_and_finish_once(self):
        self.approve()
        with approval_db(self.path) as db:
            self.assertEqual(version_summary(db)['approved'],1)
            claim = claim_version(db)
            self.assertEqual(claim[0]['case_id'],self.cid)
            self.assertIsNone(claim_version(db))
            finish_version(db,self.cid,'queued',document_id='new-doc')
            self.assertEqual(get_version_approval(db,self.cid)['state'],'queued')
            self.assertEqual(version_summary(db)['approved'],0)

    def test_exact_sha_version_download(self):
        case = {'detection_kind':'changed_requires_review','sha256':SHA,
                'source':'admission','article_url':A_URL,'attachment_url':F_URL,'file_kind':'pdf'}
        approval = {'expected_sha256': SHA}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'file.pdf'
            def downloader(attachment, source, stage):
                stage.write_bytes(DATA)
                return len(DATA), SHA
            result = verify_changed(case, approval, path,
                inspector=lambda *_: (self.article, '<html></html>'),downloader=downloader)
            self.assertEqual(result[3], SHA)
            self.assertTrue(path.is_file())

    def test_changed_sha_blocks(self):
        case = {'detection_kind':'changed_requires_review','sha256':SHA,
                'source':'admission','article_url':A_URL,'attachment_url':F_URL,'file_kind':'pdf'}
        with tempfile.TemporaryDirectory() as d:
            def downloader(attachment, source, stage):
                stage.write_bytes(b'changed after approval')
                return stage.stat().st_size, hashlib.sha256(stage.read_bytes()).hexdigest()
            with self.assertRaises(ApprovalBlocked):
                verify_changed(case,{'expected_sha256':SHA},Path(d)/'file.pdf',
                    inspector=lambda *_:(self.article,'<html></html>'),downloader=downloader)


class FakeClient:
    def __init__(self):
        self.pages = {
            'https://admission.tnut.edu.vn/thong-bao': '''<html><body>
                <a href="/thong-bao/chuong-trinh-test">Chương trình đào tạo</a>
                <a href="/thong-bao/quy-che-test">Quy chế đào tạo</a>
                <a href="/admin">admin</a></body></html>''',
            'https://admission.tnut.edu.vn/thong-bao/chuong-trinh-test':
                '<html><body><h1>Chương trình đào tạo</h1><main>Giáo dục</main></body></html>',
            'https://admission.tnut.edu.vn/thong-bao/quy-che-test':
                '<html><body><h1>Quy chế đào tạo</h1><a href="/uploads/quy-che.pdf">PDF</a></body></html>',
        }
    def get_html(self,url,source):
        return self.pages[url]


class CoverageTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.path = Path(t.name)/'coverage.sqlite3'

    def test_persistent_frontier_spreads_across_runs(self):
        with catalog_db(self.path) as db:
            seed_pages(db,'admission')
            first = scan_source(db,'admission',1,client=FakeClient())
            self.assertEqual(first['scanned'],1)
            self.assertEqual(first['new_urls'],2)
            second = scan_source(db,'admission',2,client=FakeClient())
            self.assertEqual(second['articles'],2)
        view = catalog_candidates('admission',1,'binary',path=self.path)
        other = catalog_candidates('admission',1,'binary',path=self.path)
        self.assertEqual(len(view.articles),1)
        self.assertNotEqual(view.articles[0].url,other.articles[0].url)
        html = catalog_candidates('admission',1,'html',path=self.path)
        self.assertEqual(html.articles[0].url,view.articles[0].url)

    def test_preview_does_not_advance_cursor(self):
        with catalog_db(self.path) as db:
            seed_pages(db,'admission')
            scan_source(db,'admission',3,client=FakeClient())
        before = catalog_candidates('admission',1,'binary',rotate=False,path=self.path)
        again = catalog_candidates('admission',1,'binary',rotate=False,path=self.path)
        self.assertEqual(before.articles[0].url,again.articles[0].url)

    def test_sensitive_titles_excluded(self):
        html = '<html><h1>Danh sách sinh viên và mã sinh viên</h1></html>'
        preview, links = parse_discovery('admission',A_URL,html)
        self.assertIsNone(preview)

    def test_untrusted_seed_rejected(self):
        with catalog_db(self.path) as db:
            with self.assertRaises(ValueError):
                seed_pages(db,'admission',['http://evil.example/'])


class PublicationContractsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fake_db = types.ModuleType('db_session')
        fake_db.get_db = lambda: None
        fake_auth = types.ModuleType('routers.auth')
        fake_auth.get_current_admin = lambda: None
        import sqlalchemy.types as satypes
        pkg = types.ModuleType('pgvector')
        pkg.__path__ = []
        pgsa = types.ModuleType('pgvector.sqlalchemy')
        class VECTOR(satypes.UserDefinedType):
            cache_ok = True
            def __init__(self, dimensions): self.dimensions = dimensions
            def get_col_spec(self, **kwargs): return 'VECTOR'
        pgsa.VECTOR = VECTOR
        with patch.dict(sys.modules, {'db_session':fake_db, 'routers.auth':fake_auth,
                                      'pgvector':pkg, 'pgvector.sqlalchemy':pgsa}):
            cls.publication = importlib.import_module('routers.admin_rag_publication')

    def test_reviewer_confirms_all(self):
        p = self.publication
        with self.assertRaises(ValueError):
            p.PublishApproval(scope_type='general',confirmed_read_extracted_content=True,
                              confirmed_no_private_data=False,confirmed_validity_and_scope=True,
                              reviewer_note='Reviewed content and official source')

    def test_specific_scope_requires_rule(self):
        p = self.publication
        with self.assertRaises(ValueError):
            p.PublishApproval(scope_type='specific',scope_rules=[],
                confirmed_read_extracted_content=True,confirmed_no_private_data=True,
                confirmed_validity_and_scope=True,reviewer_note='Reviewed content and official source')

    def test_general_scope_rejects_specific_rules(self):
        p = self.publication
        with self.assertRaises(ValueError):
            p.PublishApproval(scope_type='general',scope_rules=[{'cohort':'K62'}],
                confirmed_read_extracted_content=True,confirmed_no_private_data=True,
                confirmed_validity_and_scope=True,reviewer_note='Reviewed official document and source')

    def test_valid_specific_scope(self):
        p = self.publication
        accepted = p.PublishApproval(scope_type='specific',scope_rules=[{'cohort':'K62'}],
                confirmed_read_extracted_content=True,confirmed_no_private_data=True,
                confirmed_validity_and_scope=True,reviewer_note='Reviewed source document and cohort applicability')
        self.assertEqual(accepted.scope_rules[0].cohort,'K62')


if __name__=='__main__': unittest.main()
