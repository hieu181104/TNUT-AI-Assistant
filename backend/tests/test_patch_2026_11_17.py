"""Regression tests for HTML snapshot drift, broad RAG, temporal RAG and Portal formats."""
from __future__ import annotations

import hashlib
from datetime import date
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

import pytest
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import dialect

# CI/offline test containers may omit pgvector; this stub is only for compiling
# SQLAlchemy search predicates. Real deployments must install pgvector.
import sys
import types
try:
    from pgvector.sqlalchemy import VECTOR
except ImportError:
    from sqlalchemy.types import UserDefinedType
    module=types.ModuleType('pgvector')
    submodule=types.ModuleType('pgvector.sqlalchemy')
    class FakeVector(UserDefinedType):
        cache_ok=True
        def __init__(self, dim): self.dim=dim
        def get_col_spec(self, **kw): return f'VECTOR({self.dim})'
    submodule.VECTOR=FakeVector
    module.sqlalchemy=submodule
    sys.modules['pgvector']=module
    sys.modules['pgvector.sqlalchemy']=submodule

from services.tnut_web_ingest import Article, Attachment
from services.tnut_web_review_queue import upsert_case
from services.tnut_web_approvals import approval_db, approve_ingest, get_approval
from services.tnut_html_snapshot import store_snapshot, load_snapshot
from services.tnut_web_approved_ingest import process_approved_once
from services.tnut_web_version_review import verify_changed
from services.rag_temporal import infer_historical_date
from services.rag_history import eligible_snapshot, scope_label, valid_on_date, end_of_day_utc
from services.semantic_search import SearchContext, _eligibility_filters
from services.portal_formats import check_visible_content, classify_attachment
from services.portal_auto_sync import parse_args
from models.entities import DocumentChunk, Document

SOURCE = 'admission'
URL = 'https://admission.tnut.edu.vn/thong-bao/diem-ngoai-ngu-2026'
TEXT = ('Mức quy đổi ngoại ngữ áp dụng cho thí sinh xét tuyển năm 2026. ' * 9).strip()


def create_html_case(tmp_path, text=TEXT):
    path=tmp_path/'inbox.sqlite3'
    article=Article(SOURCE,URL,'Điểm quy đổi ngoại ngữ 2026',len(text),())
    attachment=Attachment(1,'HTML',URL,'HTML: Điểm quy đổi ngoại ngữ 2026')
    digest=hashlib.sha256(text.encode()).hexdigest()
    with approval_db(path) as db:
        case_id,_=upsert_case(db,article=article,attachment=attachment,
                   audit={'status':'new_unregistered','sha256':digest})
        store_snapshot(db,case_id,text.encode())
    return path,case_id,digest


def test_approved_html_uses_exact_evidence_not_changed_live_page(tmp_path):
    path,case_id,digest=create_html_case(tmp_path)
    with approval_db(path) as db:
        approve_ingest(db,case_id,'admin','Reviewed original HTML text and privacy')
    def no_network(*args):
        raise AssertionError('Changing website must not be re-fetched for this reviewed SHA')
    def persist(article, attachment, stage, size, sha):
        assert article.url==URL
        assert attachment.kind=='HTML'
        assert sha==digest
        assert stage.read_bytes()==TEXT.encode()
        return 'queued',str(uuid4())
    result=process_approved_once(db_path=path,inspector=no_network,persist_html=persist)
    assert result['state']=='queued'


def test_html_snapshot_cannot_be_replaced_or_tampered(tmp_path):
    path,case_id,digest=create_html_case(tmp_path)
    with approval_db(path) as db:
        assert store_snapshot(db,case_id,TEXT.encode()) is False
        with pytest.raises(ValueError,match='does not match'):
            store_snapshot(db,case_id,(TEXT+' changed').encode())
        db.execute('UPDATE web_html_snapshots SET content=? WHERE case_id=?',(b'changed',case_id))
        db.commit()
        with pytest.raises(ValueError,match='integrity'):
            load_snapshot(db,case_id)


def test_version_html_snapshot_ignores_new_live_bytes(tmp_path):
    digest=hashlib.sha256(TEXT.encode()).hexdigest()
    case={'source':SOURCE,'article_url':URL,'attachment_url':URL,
          'file_kind':'html','detection_kind':'changed_requires_review',
          'sha256':digest,'file_name':'HTML: Điểm quy đổi 2026'}
    target=tmp_path/'new.txt'
    article,attachment,size,actual=verify_changed(case,{'expected_sha256':digest},target,
         inspector=lambda *_: pytest.fail('version HTML should use approved local bytes'),
         html_snapshot=TEXT.encode())
    assert actual==digest and size==len(TEXT.encode())
    assert article.url==URL and attachment.kind=='HTML'


def test_scope_broad_and_temporal_sql_are_distinct():
    broad_sql=' AND '.join(str(x.compile(dialect=dialect())) for x in _eligibility_filters(SearchContext()))
    assert 'document_scopes' in broad_sql
    assert 'documents.is_active' in broad_sql
    temporal_sql=' AND '.join(str(x.compile(dialect=dialect())) for x in
                          _eligibility_filters(SearchContext(as_of=date(2025,9,1))))
    assert 'rag_lifecycle_events' in temporal_sql
    assert 'document_processing_jobs' in temporal_sql
    assert 'documents.is_active' not in temporal_sql
    assert 'document_chunks.is_active' not in temporal_sql


def test_infer_historical_date_only_when_explicit():
    today=date(2026,11,17)
    assert infer_historical_date('Mức học phí sinh viên K58?',today) is None
    assert infer_historical_date('Học phí năm học 2023-2024?',today) is None
    assert infer_historical_date('Năm 2024 tuyển sinh ra sao?',today) is None
    assert infer_historical_date('Năm học 2026-2027 thế nào?',today) is None
    assert infer_historical_date('Quy định ngày 2/10/2022?',today) is None
    assert infer_historical_date('Tra cứu lịch sử tại ngày 2025-09-01',today)==date(2025,9,1)
    assert end_of_day_utc(date(2024,1,1)).isoformat()=='2024-01-01T17:00:00+00:00'


def test_historical_scope_and_validity_are_snapshot_bound():
    import json
    event=json.dumps({'scope_type':'specific','rules':[
        {'academic_year':'2024-2025','cohort':'K58','major_group':None}],
        'effective_from':'2024-08-01','effective_to':'2025-07-31'})
    assert eligible_snapshot(event,SearchContext())
    assert eligible_snapshot(event,SearchContext(cohort='K58',academic_year='2024-2025'))
    assert not eligible_snapshot(event,SearchContext(cohort='K62',academic_year='2024-2025'))
    assert valid_on_date(event,date(2024,9,1),date(2026,8,1),None)
    assert not valid_on_date(event,date(2026,9,1),None,None)
    assert 'K58' in scope_label(event)


def test_portal_html_guard_and_office_format_detection(tmp_path):
    body='Portal TNUT: Thông báo chính thức về đào tạo, tuyển sinh'
    content='Nội dung công khai học tập và đăng ký môn học cho sinh viên. '*5
    assert check_visible_content('Thông báo chính thức',body,content)
    with pytest.raises(ValueError, match='title'):
        check_visible_content('Khác hoàn toàn',body,content)
    for kind,filename in (('docx','word/document.xml'),('pptx','ppt/presentation.xml')):
        path=tmp_path/f'test-{kind}.zip'
        with ZipFile(path,'w') as z:z.writestr(filename,'a'*100)
        assert classify_attachment(path)==kind
    invalid=tmp_path/'bad.dat';invalid.write_bytes(b'not a document'*8)
    with pytest.raises(ValueError, match='Unsupported'):
        classify_attachment(invalid)


def test_portal_flags_are_opt_in():
    assert not parse_args([]).include_html
    assert not parse_args([]).include_office
    args=parse_args(['--ingest','--include-html','--include-office'])
    assert args.ingest and args.include_html and args.include_office


def test_legacy_blocked_html_can_recover_only_original_sha(tmp_path, monkeypatch):
    from services.tnut_web_html_recovery import recover_blocked_html
    path, case_id, digest = create_html_case(tmp_path)
    with approval_db(path) as db:
        db.execute('DELETE FROM web_html_snapshots WHERE case_id=?',(case_id,))
        db.commit()
        approve_ingest(db,case_id,'admin','Confirmed original public article and approved hash')
        db.execute("UPDATE web_ingest_approvals SET state='blocked', attempt_count=1, "
                   "last_error='ApprovalBlocked: HTML text changed after review' WHERE case_id=?",(case_id,))
        db.commit()
    result=recover_blocked_html(case_id, db_path=path, inspector=lambda src,url:(
        Article(SOURCE,URL,'Điểm quy đổi ngoại ngữ 2026',len(TEXT),()),'mock html'), preview=lambda html:TEXT)
    assert result['state']=='approved'
    with approval_db(path) as db:
        assert load_snapshot(db,case_id)==TEXT.encode()
        assert db.execute('SELECT state FROM web_ingest_approvals WHERE case_id=?',
                          (case_id,)).fetchone()['state']=='approved'


def test_legacy_blocked_html_must_not_reapprove_new_sha(tmp_path, monkeypatch):
    from services.tnut_web_html_recovery import recover_blocked_html
    path,case_id,_=create_html_case(tmp_path)
    with approval_db(path) as db:
        db.execute('DELETE FROM web_html_snapshots WHERE case_id=?',(case_id,))
        db.commit()
        approve_ingest(db,case_id,'admin','Confirmed public original content and privacy')
        db.execute("UPDATE web_ingest_approvals SET state='blocked', attempt_count=1, "
                   "last_error='HTML text changed after review' WHERE case_id=?",(case_id,))
        db.commit()
    with pytest.raises(ValueError,match='differs'):
        recover_blocked_html(case_id, db_path=path, inspector=lambda src,url:(
            Article(SOURCE,URL,'Điểm quy đổi ngoại ngữ 2026',len(TEXT),()),'mock html'), preview=lambda html:TEXT+' changed')
    with approval_db(path) as db:
        assert load_snapshot(db,case_id) is None
        assert get_approval(db,case_id)['state']=='blocked'
