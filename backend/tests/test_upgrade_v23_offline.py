"""Offline checks for separate Web attachment identity and SHA-bound review cases.

No network, database credentials or permanent SQLite files required.
"""
import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path
from uuid import uuid4
from unittest.mock import patch

import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, Session


class Base(DeclarativeBase):
    pass


class TestDocument(Base):
    __tablename__ = 'documents'
    id: Mapped[object] = mapped_column(sa.Uuid, primary_key=True)
    source_url: Mapped[str] = mapped_column(sa.Text)
    source_type: Mapped[str] = mapped_column(sa.String)
    category: Mapped[str] = mapped_column(sa.String)


attachments = sa.Table('web_attachments', Base.metadata,
    sa.Column('id', sa.Uuid, primary_key=True),
    sa.Column('file_url', sa.Text),
    sa.Column('file_name', sa.String))

versions = sa.Table('web_attachment_versions', Base.metadata,
    sa.Column('attachment_id', sa.Uuid, nullable=False),
    sa.Column('document_id', sa.Uuid, nullable=False))


class PublicationIdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import pathlib
        test_path = pathlib.Path(__file__).resolve().parents[1] / 'services' / 'tnut_publication_identity.py'
        fake_models = types.ModuleType('models.entities')
        fake_models.Document = TestDocument
        fake_registry = types.ModuleType('services.tnut_web_registry')
        fake_registry.versions = versions
        fake_registry.attachments = attachments
        cls.inject = patch.dict(sys.modules, {'models.entities': fake_models,
                                              'services.tnut_web_registry': fake_registry})
        cls.inject.start()
        spec = importlib.util.spec_from_file_location('_test_publication_identity', test_path)
        cls.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.module)
        cls.engine = sa.create_engine('sqlite://')
        Base.metadata.create_all(cls.engine)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()
        cls.inject.stop()

    def setUp(self):
        self.db = Session(self.engine)
        self.db.execute(sa.delete(versions))
        self.db.execute(sa.delete(attachments))
        self.db.execute(sa.delete(TestDocument))
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def test_two_independent_pdfs_on_same_article(self):
        a, b = TestDocument(id=uuid4(), source_url='https://tnut.edu.vn/article',
                            source_type='pdf', category='web_tnut'), TestDocument(
                            id=uuid4(), source_url='https://tnut.edu.vn/article',
                            source_type='pdf', category='web_tnut')
        self.db.add_all([a,b]); self.db.flush()
        self.db.execute(versions.insert(), [{'attachment_id':uuid4(), 'document_id':a.id},
                                            {'attachment_id':uuid4(), 'document_id':b.id}])
        self.db.commit()
        key_a, family_a = self.module.publication_family(self.db,a)
        key_b, family_b = self.module.publication_family(self.db,b)
        self.assertNotEqual(key_a,key_b)
        self.assertEqual(family_a,{a.id})
        self.assertEqual(family_b,{b.id})

    def test_changed_version_stays_in_same_attachment_family(self):
        a, b = [TestDocument(id=uuid4(), source_url='https://tnut.edu.vn/article',
                              source_type='pdf',category='web_tnut') for _ in range(2)]
        self.db.add_all([a,b]); self.db.flush()
        ident=uuid4()
        self.db.execute(versions.insert(), [{'attachment_id':ident,'document_id':a.id},
                                            {'attachment_id':ident,'document_id':b.id}])
        self.db.commit()
        key, family = self.module.publication_family(self.db,b)
        self.assertEqual(key, 'attachment:'+str(ident))
        self.assertEqual(family,{a.id,b.id})

    def test_preview_uses_exact_file_not_generic_article(self):
        doc=TestDocument(id=uuid4(),source_url='https://tnut.edu.vn/article',
                         source_type='pdf', category='web_tnut')
        self.db.add(doc); self.db.flush()
        ident=uuid4()
        self.db.execute(attachments.insert().values(id=ident,
            file_url='https://tnut.edu.vn/uploads/unique.pdf',file_name='unique.pdf'))
        self.db.execute(versions.insert().values(attachment_id=ident,document_id=doc.id))
        self.db.commit()
        item=self.module.registered_attachment(self.db, doc)
        self.assertEqual(item['url'],'https://tnut.edu.vn/uploads/unique.pdf')
        self.assertEqual(item['name'],'unique.pdf')

    def test_missing_registry_fails_closed(self):
        a=TestDocument(id=uuid4(),source_url='https://tnut.edu.vn/article',source_type='pdf',category='web_tnut')
        self.db.add(a);self.db.commit()
        with self.assertRaises(HTTPException) as context:
            self.module.publication_family(self.db,a)
        self.assertEqual(context.exception.status_code,409)

    def test_html_versions_share_url_not_binary_attachment(self):
        a,b = [TestDocument(id=uuid4(), source_url='https://tnut.edu.vn/html-only',
                             source_type='text',category='web_tnut') for _ in range(2)]
        self.db.add_all([a,b]);self.db.commit()
        key,family=self.module.publication_family(self.db,a)
        self.assertTrue(key.startswith('html:'))
        self.assertEqual(family,{a.id,b.id})


class HtmlCaseIdentityTests(unittest.TestCase):
    def test_changed_digest_creates_separate_pending_case(self):
        from services.tnut_web_review_queue import connect, upsert_case
        article=types.SimpleNamespace(source='main', url='https://tnut.edu.vn/article')
        attachment=types.SimpleNamespace(kind='HTML', url=article.url, name='HTML: Example')
        with tempfile.TemporaryDirectory() as dirname:
            with connect(Path(dirname)/'inbox.sqlite3') as conn:
                old_id,_ = upsert_case(conn,article=article,attachment=attachment,
                          audit={'sha256':'a'*64, 'status':'new_unregistered'})
                new_id,created = upsert_case(conn,article=article,attachment=attachment,
                          audit={'sha256':'b'*64,'status':'new_unregistered'})
                self.assertTrue(created)
                self.assertNotEqual(old_id,new_id)
                state=conn.execute('SELECT review_status FROM review_cases WHERE case_id=?',(new_id,)).fetchone()[0]
                self.assertEqual(state,'pending')


if __name__ == '__main__':
    unittest.main()
