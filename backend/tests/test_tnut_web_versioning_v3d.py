"""v3d offline safety tests. Never touch TNUT websites or production database."""
from __future__ import annotations

import hashlib
import io
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.orm import Session, declarative_base, mapped_column

from services.tnut_web_ingest import Article, Attachment
from services.tnut_web_registry import (
    articles, attachments, metadata, register_existing, load_history, versions,
)
from services.tnut_web_versioning import (
    ExpectedChange, create_review_version, determine_next, main,
)

BASE = declarative_base()


class FakeDocument(BASE):
    __tablename__ = 'documents'
    id = mapped_column(sa.Uuid(as_uuid=True), primary_key=True, default=uuid4)
    title = mapped_column(sa.String(255))
    document_number = mapped_column(sa.String(255))
    category = mapped_column(sa.String(255))
    source_type = mapped_column(sa.String(20))
    source_url = mapped_column(sa.String(2048))
    storage_path = mapped_column(sa.String(500))
    issued_at = mapped_column(sa.DateTime)
    effective_from = mapped_column(sa.DateTime)
    effective_to = mapped_column(sa.DateTime)
    scope_type = mapped_column(sa.String(50))
    version_no = mapped_column(sa.Integer)
    replaces_document_id = mapped_column(sa.Uuid(as_uuid=True))
    status = mapped_column(sa.String(32))
    is_active = mapped_column(sa.Boolean)
    created_by = mapped_column(sa.Uuid(as_uuid=True))


class FakeJob(BASE):
    __tablename__ = 'document_processing_jobs'
    id = mapped_column(sa.Uuid(as_uuid=True), primary_key=True, default=uuid4)
    document_id = mapped_column(sa.Uuid(as_uuid=True))
    requested_by = mapped_column(sa.Uuid(as_uuid=True))
    job_type = mapped_column(sa.String(50))
    status = mapped_column(sa.String(50))


MAIN = 'https://tnut.edu.vn/chuong-trinh-dao-tao-tu-xa-ky-thuat-xay-dung-dz15179.html'
FILE = Attachment(1, 'PDF', 'https://tnut.edu.vn/uploads/art/files/202406/15179/test.pdf', 'test.pdf')
ARTICLE = Article('main', MAIN, 'Chương trình đào tạo kỹ thuật xây dựng', 0, (FILE,))
OLD = b'%PDF-1.4\nPrevious training program'
NEW = b'%PDF-1.7\nUpdated training program'
OLD_SHA = hashlib.sha256(OLD).hexdigest()
NEW_SHA = hashlib.sha256(NEW).hexdigest()


class VersioningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = self.root / 'storage' / 'documents'
        self.store.mkdir(parents=True)
        self.old_file = self.store / 'old.pdf'
        self.old_file.write_bytes(OLD)
        self.new_file = self.root / 'staged.pdf'
        self.new_file.write_bytes(NEW)
        self.engine = sa.create_engine('sqlite+pysqlite:///:memory:')
        BASE.metadata.create_all(self.engine)
        # Registry has its own SQLAlchemy metadata. Its FK target only needs
        # a minimal table declaration; DB table is created by BASE.
        if 'documents' not in metadata.tables:
            sa.Table('documents', metadata,
                     sa.Column('id', sa.Uuid(as_uuid=True), primary_key=True))
        metadata.create_all(self.engine, tables=[articles, attachments, versions])
        self.db = Session(self.engine)
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.db.close)
        self.old_doc = FakeDocument(
            title='QĐ391 CTĐTTX', category='web_tnut', source_type='pdf',
            source_url=MAIN, storage_path='storage/documents/old.pdf',
            scope_type='general', status='ready', version_no=1, is_active=True,
        )
        self.db.add(self.old_doc)
        self.db.flush()
        register_existing(self.db, ARTICLE, FILE, OLD_SHA, len(OLD), self.old_doc.id)
        self.db.commit()
        models = types.ModuleType('models')
        entities = types.ModuleType('models.entities')
        entities.Document = FakeDocument
        entities.DocumentProcessingJob = FakeJob
        self.module_patch = patch.dict(sys.modules, {'models': models, 'models.entities': entities})
        self.module_patch.start()
        self.addCleanup(self.module_patch.stop)
        self.path_patch = patch('services.tnut_web_versioning._existing_file_path',
                                return_value=self.old_file)
        self.path_patch.start()
        self.addCleanup(self.path_patch.stop)
        self.storage_patch = patch('services.tnut_web_versioning.STORAGE_DIR', self.store)
        self.storage_patch.start()
        self.addCleanup(self.storage_patch.stop)
        self.base_patch = patch('services.tnut_web_versioning.BASE_DIR', self.root)
        self.base_patch.start()
        self.addCleanup(self.base_patch.stop)
        self.scan_patch = patch('services.tnut_web_versioning.matching_existing_documents',
                                return_value=[])
        self.scan_patch.start()
        self.addCleanup(self.scan_patch.stop)

    def attempt(self, sha=NEW_SHA, content=NEW, expected=None, article=ARTICLE, file=FILE):
        self.new_file.write_bytes(content)
        expected = expected or ExpectedChange(self.old_doc.id, OLD_SHA, sha)
        result = create_review_version(self.db, article, file,
                                       self.new_file, sha, len(content), expected)
        self.db.commit()
        return result

    def test_changed_creates_one_inactive_version_and_one_job(self):
        outcome, detail = self.attempt()
        self.assertEqual(outcome, 'version_queued')
        new_id = detail.split('|')[0]
        new_doc = self.db.get(FakeDocument, UUID(new_id))
        # SQLite UUID type also accepts string via explicit UUID conversion.
        self.assertIsNotNone(new_doc)
        self.assertFalse(new_doc.is_active)
        self.assertEqual(new_doc.scope_type, 'unknown')
        self.assertEqual(new_doc.status, 'processing')
        self.assertEqual(new_doc.version_no, 2)
        self.assertEqual(new_doc.replaces_document_id, self.old_doc.id)
        self.assertTrue(self.old_doc.is_active)
        self.assertEqual(self.old_doc.status, 'ready')
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(FakeJob)), 1)
        history = load_history(self.db, ARTICLE.source, ARTICLE.url, FILE.url)
        self.assertEqual([h.version_no for h in history], [1, 2])
        self.assertEqual([h.sha256 for h in history], [OLD_SHA, NEW_SHA])

    def test_idempotent_new_file_no_more_jobs(self):
        self.attempt()
        self.assertEqual(self.attempt()[0], 'unchanged')
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(FakeJob)), 1)

    def test_previous_version_file_unchanged(self):
        self.attempt()
        self.assertEqual(self.old_file.read_bytes(), OLD)

    def test_refuses_mismatched_approval_digest(self):
        with self.assertRaisesRegex(ValueError, 'explicitly approved'):
            self.attempt(expected=ExpectedChange(self.old_doc.id, OLD_SHA, 'a' * 64))
        self.db.rollback()
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(FakeJob)), 0)

    def test_refuses_baseline_id_change(self):
        with self.assertRaisesRegex(ValueError, 'baseline changed'):
            self.attempt(expected=ExpectedChange(uuid4(), OLD_SHA, NEW_SHA))
        self.db.rollback()

    def test_refuses_baseline_hash_change(self):
        with self.assertRaisesRegex(ValueError, 'baseline changed'):
            self.attempt(expected=ExpectedChange(self.old_doc.id, 'a' * 64, NEW_SHA))
        self.db.rollback()

    def test_refuses_missing_old_file(self):
        self.old_file.unlink()
        with self.assertRaisesRegex(ValueError, 'stored file'):
            self.attempt()
        self.db.rollback()

    def test_refuses_modified_old_file(self):
        self.old_file.write_bytes(b'%PDF-1.4\nmodified')
        with self.assertRaisesRegex(ValueError, 'stored file'):
            self.attempt()
        self.db.rollback()

    def test_refuses_not_ready(self):
        self.old_doc.status = 'processing'
        self.db.commit()
        with self.assertRaisesRegex(ValueError, 'not ready'):
            self.attempt()
        self.db.rollback()

    def test_cross_source_cannot_supersede_portal_document(self):
        self.old_doc.source_url = 'https://portal.tnut.edu.vn/#/home'
        self.db.commit()
        outcome, _ = self.attempt()
        self.assertEqual(outcome, 'cross_source_requires_review')
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(FakeJob)), 0)

    def test_duplicate_bytes_other_doc_refused(self):
        with patch('services.tnut_web_versioning.matching_existing_documents',
                   return_value=[self.old_doc]):
            outcome, _ = self.attempt()
        self.assertEqual(outcome, 'existing_bytes_require_review')
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(FakeJob)), 0)

    def test_historical_digest_rejected(self):
        self.attempt()
        outcome, _ = self.attempt(sha=OLD_SHA, content=OLD,
                                  expected=ExpectedChange(self.old_doc.id, OLD_SHA, OLD_SHA))
        self.assertEqual(outcome, 'historical_duplicate')
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(FakeJob)), 1)

    def test_unchanged_baseline_no_new_version(self):
        outcome, _ = self.attempt(sha=OLD_SHA, content=OLD,
                                  expected=ExpectedChange(self.old_doc.id, OLD_SHA, OLD_SHA))
        self.assertEqual(outcome, 'unchanged')
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(FakeJob)), 0)

    def test_unregistered_file_never_upgraded(self):
        fresh = Attachment(1, 'PDF', 'https://tnut.edu.vn/uploads/other.pdf', 'other.pdf')
        article = Article('main', MAIN, ARTICLE.title, 0, (fresh,))
        outcome, doc_id = self.attempt(article=article, file=fresh)
        self.assertEqual((outcome, doc_id), ('unregistered', None))
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(FakeJob)), 0)

    def test_plan_changed_and_nonchanged(self):
        history = load_history(self.db, ARTICLE.source, ARTICLE.url, FILE.url)
        self.assertEqual(determine_next(history, self.old_doc, NEW_SHA)['status'], 'changed_requires_review')
        self.assertEqual(determine_next(history, self.old_doc, OLD_SHA)['status'], 'unchanged')
        self.assertEqual(determine_next([], None, NEW_SHA)['status'], 'unregistered')
        self.assertEqual(determine_next(history, self.old_doc, NEW_SHA, 'https://admission.tnut.edu.vn/x')['status'], 'cross_source_requires_review')

    def test_default_command_no_file_download(self):
        with patch('services.tnut_web_versioning.inspect_article', return_value=(ARTICLE, '')) as inspect, \
             patch('services.tnut_web_versioning.download_file', side_effect=AssertionError('download forbidden')):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(['--source', 'main', '--article-url', MAIN]), 0)
            inspect.assert_called_once()

    def test_upgrade_requires_approval_flags(self):
        with patch('services.tnut_web_versioning.inspect_article', side_effect=AssertionError('should not fetch')):
            with redirect_stderr(io.StringIO()):
                self.assertEqual(main(['--source', 'main', '--article-url', MAIN,
                                       '--queue-upgrade']), 1)


if __name__ == '__main__':
    unittest.main()
