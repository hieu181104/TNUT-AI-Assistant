from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select, update, text
from sqlalchemy.orm import Session

from db_session import get_db
from models.entities import Document, DocumentChunk, DocumentProcessingJob, DocumentScope, User, RagPublicationDecision
from routers.auth import get_current_admin
from services.rag_history import write_event
from services.tnut_publication_identity import publication_family, registered_attachment

router = APIRouter(prefix='/admin/rag-publication', tags=['Admin - RAG Publication'])
DB = Annotated[Session, Depends(get_db)]
Admin = Annotated[User, Depends(get_current_admin)]
VN_TZ = timezone(timedelta(hours=7))
WEB_CATEGORIES = {'web_tnut', 'web_tuyen_sinh'}


class ScopeRule(BaseModel):
    academic_year: str | None = Field(default=None, max_length=9)
    cohort: str | None = Field(default=None, max_length=20)
    major_group: str | None = Field(default=None, max_length=100)
    description: str | None = Field(default=None, max_length=500)

    @model_validator(mode='after')
    def not_empty(self):
        if not any((v or '').strip() for v in (self.academic_year, self.cohort, self.major_group)):
            raise ValueError('Specific scope rule must restrict year, cohort or major')
        return self


class PublishApproval(BaseModel):
    scope_type: Literal['general', 'specific']
    scope_rules: list[ScopeRule] = Field(default_factory=list, max_length=30)
    confirmed_read_extracted_content: bool
    confirmed_no_private_data: bool
    confirmed_validity_and_scope: bool
    reviewer_note: str = Field(min_length=15, max_length=2000)
    replace_previous_active: bool = False

    @model_validator(mode='after')
    def consistent(self):
        if not all((self.confirmed_read_extracted_content, self.confirmed_no_private_data,
                    self.confirmed_validity_and_scope)):
            raise ValueError('All publication review confirmations are required')
        if (self.scope_type == 'general' and self.scope_rules) or (self.scope_type == 'specific' and not self.scope_rules):
            raise ValueError('Specific requires rules; general cannot contain rules')
        if len(self.reviewer_note.strip()) < 15:
            raise ValueError('Provide a substantive reviewer note')
        return self


class Withdrawal(BaseModel):
    reviewer_note: str = Field(min_length=15, max_length=2000)


def assert_web_doc(doc: Document):
    if doc.category not in WEB_CATEGORIES or not doc.source_url:
        raise HTTPException(409, 'This publication API is limited to imported TNUT Web documents')
    from services.tnut_web_ingest import check_article_url
    try:
        check_article_url(doc.source_url, 'admission' if doc.category == 'web_tuyen_sinh' else 'main')
    except ValueError as exc:
        raise HTTPException(409, 'Untrusted Web document source URL') from exc


def latest_success(db: Session, document_id: UUID):
    return db.scalar(select(DocumentProcessingJob).where(
        DocumentProcessingJob.document_id == document_id, DocumentProcessingJob.status == 'success'
    ).order_by(DocumentProcessingJob.finished_at.desc(), DocumentProcessingJob.created_at.desc()).limit(1))


def inspect_readiness(db: Session, doc: Document) -> dict:
    job = latest_success(db, doc.id)
    rows = db.execute(select(
        func.count(DocumentChunk.id),
        func.count(DocumentChunk.embedding),
    ).where(DocumentChunk.document_id == doc.id,
            DocumentChunk.processing_job_id == job.id if job else False)).one()
    running = db.scalar(select(DocumentProcessingJob.id).where(
        DocumentProcessingJob.document_id == doc.id,
        DocumentProcessingJob.status.in_(('queued','processing'))).limit(1))
    today = datetime.now(VN_TZ).date()
    reasons = []
    if doc.status != 'ready': reasons.append('Document is not ready')
    if not job: reasons.append('Successful processing job is missing')
    if running: reasons.append('A processing job is still running')
    if rows[0] == 0 or rows[0] != rows[1]: reasons.append('Missing or incomplete chunk embeddings')
    if doc.effective_from and doc.effective_from > today: reasons.append('Document not effective yet')
    if doc.effective_to and doc.effective_to < today: reasons.append('Document expired')
    return {'job_id': str(job.id) if job else None,
            'chunks': int(rows[0]), 'embeddings': int(rows[1]), 'blocking_reasons': reasons}


def audit_publication(db, doc, admin, action, note, *, scope=None, previous=None):
    # Same PostgreSQL transaction as the document/chunk status changes.
    db.add(RagPublicationDecision(document_id=doc.id, approved_by=admin.id,
        action=action, reviewer_note=note.strip(), scope_type=scope,
        previous_document_id=previous))


@router.get('/{document_id}/preview')
def preview(document_id: UUID, db: DB, _admin: Admin,
            limit: int = Query(4, ge=1, le=8)):
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(404, 'Document not found')
    assert_web_doc(doc)
    check = inspect_readiness(db, doc)
    chunks = db.scalars(select(DocumentChunk).where(DocumentChunk.document_id == document_id)
                        .order_by(DocumentChunk.chunk_index).limit(limit)).all()
    return {'document_id': str(doc.id), 'title': doc.title, 'source_url': doc.source_url,
            'version_no': doc.version_no, 'replaces_document_id': str(doc.replaces_document_id) if doc.replaces_document_id else None,
            'status': doc.status, 'scope_type': doc.scope_type, 'is_active': doc.is_active,
            'attachment': registered_attachment(db, doc),
            'readiness': check,
            'sample_chunks': [{'chunk_index': c.chunk_index, 'content': c.content[:1800]} for c in chunks],
            'note': 'Admin must check the FULL source document, not just sample chunks'}


@router.post('/{document_id}/publish')
def publish(document_id: UUID, payload: PublishApproval, db: DB, admin: Admin):
    try:
        # Per-source serialization prevents two admins publishing different versions at once.
        doc = db.get(Document, document_id)
        if doc is None: raise HTTPException(404, 'Document not found')
        assert_web_doc(doc)
        family_key, family_ids = publication_family(db, doc)
        db.execute(text('SELECT pg_advisory_xact_lock(hashtext(:k))'),
                   {'k': 'tnut-web-publication:' + family_key})
        doc = db.scalar(select(Document).where(Document.id == document_id).with_for_update().execution_options(populate_existing=True))
        # Re-read after the advisory lock to include any newly linked version.
        _key_again, family_ids = publication_family(db, doc)
        if doc.is_active: raise HTTPException(409, 'Document already published')
        readiness = inspect_readiness(db, doc)
        if readiness['blocking_reasons']:
            raise HTTPException(409, {'checks_failed': readiness['blocking_reasons']})
        active = db.scalars(select(Document).where(
            Document.id.in_(family_ids), Document.is_active.is_(True)
        ).with_for_update()).all()
        previous = None
        if active:
            if len(active) != 1 or doc.replaces_document_id != active[0].id or not payload.replace_previous_active:
                raise HTTPException(409, 'Existing active document: explicit replacement consent required')
            previous = active[0]
        elif payload.replace_previous_active:
            raise HTTPException(409, 'No active predecessor to replace')
        if doc.replaces_document_id:
            old = db.get(Document, doc.replaces_document_id)
            if old is None or old.id not in family_ids or old.source_url != doc.source_url:
                raise HTTPException(409, 'Broken version ancestry or cross-attachment replacement')
        db.execute(update(DocumentChunk).where(DocumentChunk.document_id == doc.id).values(is_active=False))
        # No scope rules for an inactive Web document are trusted by default.
        db.query(DocumentScope).filter(DocumentScope.document_id == doc.id).delete(synchronize_session=False)
        for rule in payload.scope_rules:
            db.add(DocumentScope(document_id=doc.id, **rule.model_dump()))
        doc.scope_type = payload.scope_type
        db.execute(update(DocumentChunk).where(
            DocumentChunk.document_id == doc.id,
            DocumentChunk.processing_job_id == UUID(readiness['job_id'])
        ).values(is_active=True))
        if previous is not None:
            db.execute(update(DocumentChunk).where(DocumentChunk.document_id == previous.id).values(is_active=False))
            previous.is_active = False
            write_event(db, previous, 'deactivate', actor=admin.id)
        doc.is_active = True
        write_event(db, doc, 'publish', actor=admin.id)
        audit_publication(db, doc, admin, 'publish', payload.reviewer_note,
                          scope=payload.scope_type, previous=previous.id if previous else None)
        db.commit()
        return {'document_id': str(doc.id), 'status': 'published', 'active_chunks': readiness['chunks'],
                'scope_type': doc.scope_type, 'replaced_document_id': str(previous.id) if previous else None}
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


@router.post('/{document_id}/withdraw')
def withdraw(document_id: UUID, payload: Withdrawal, db: DB, admin: Admin):
    doc = db.get(Document, document_id)
    if doc is None: raise HTTPException(404, 'Document not found')
    assert_web_doc(doc)
    family_key, _family_ids = publication_family(db, doc)
    db.execute(text('SELECT pg_advisory_xact_lock(hashtext(:k))'),
               {'k': 'tnut-web-publication:' + family_key})
    doc = db.scalar(select(Document).where(Document.id == document_id).with_for_update().execution_options(populate_existing=True))
    if not doc.is_active:
        raise HTTPException(409, 'Document is not currently published')
    db.execute(update(DocumentChunk).where(DocumentChunk.document_id == doc.id).values(is_active=False))
    doc.is_active = False
    write_event(db, doc, 'withdraw', actor=admin.id)
    audit_publication(db, doc, admin, 'withdraw', payload.reviewer_note, scope=doc.scope_type)
    db.commit()
    return {'document_id': str(doc.id), 'status': 'withdrawn'}


@router.get('/{document_id}/history')
def publication_history(document_id: UUID, db: DB, _admin: Admin):
    doc = db.get(Document, document_id)
    if doc is None: raise HTTPException(404, 'Document not found')
    assert_web_doc(doc)
    rows = db.scalars(select(RagPublicationDecision).where(
        RagPublicationDecision.document_id == doc.id
    ).order_by(RagPublicationDecision.created_at.desc()).limit(50)).all()
    return {'items': [{'action': r.action, 'reviewer_note': r.reviewer_note,
        'scope_type': r.scope_type, 'approved_by': str(r.approved_by),
        'previous_document_id': str(r.previous_document_id) if r.previous_document_id else None,
        'created_at': r.created_at.isoformat()} for r in rows]}


@router.get('/{document_id}/versions')
def list_document_versions(document_id: UUID, db: DB, _admin: Admin):
    doc = db.get(Document, document_id)
    if doc is None: raise HTTPException(404, 'Document not found')
    assert_web_doc(doc)
    _key, family_ids = publication_family(db, doc)
    versions = db.scalars(select(Document).where(
        Document.id.in_(family_ids)
    ).order_by(Document.version_no.desc(), Document.created_at.desc()).limit(100)).all()
    return {'source_url': doc.source_url, 'items': [
        {'document_id': str(v.id), 'version_no': v.version_no,
         'replaces_document_id': str(v.replaces_document_id) if v.replaces_document_id else None,
         'status': v.status, 'scope_type': v.scope_type, 'is_active': v.is_active}
        for v in versions]}
