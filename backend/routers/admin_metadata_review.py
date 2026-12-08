from __future__ import annotations

import json
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from db_session import get_db
from models.entities import Document, DocumentProcessingJob, DocumentScope, RagPublicationDecision, User
from routers.auth import get_current_admin
from routers.admin_portal_review import PortalScopeRule

router = APIRouter(prefix='/admin/documents', tags=['Admin - Metadata Review'])
DB = Annotated[Session, Depends(get_db)]
Admin = Annotated[User, Depends(get_current_admin)]


class MetadataReview(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    document_number: str | None = Field(default=None, max_length=100)
    issued_at: date | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    scope_type: Literal['general', 'specific', 'unknown']
    scope_rules: list[PortalScopeRule] = Field(default_factory=list, max_length=30)
    reviewer_note: str = Field(min_length=15, max_length=500)
    confirmed_against_original: bool

    @model_validator(mode='after')
    def checked(self):
        if self.effective_from and self.effective_to and self.effective_to < self.effective_from:
            raise ValueError('effective_to is before effective_from')
        if self.scope_type == 'specific' and not self.scope_rules:
            raise ValueError('Specific scope needs a rule')
        if self.scope_type != 'specific' and self.scope_rules:
            raise ValueError('Only specific scope can have rules')
        return self


def snapshot(doc, rules):
    return {'title': doc.title, 'document_number': doc.document_number,
            'issued_at': str(doc.issued_at) if doc.issued_at else None,
            'effective_from': str(doc.effective_from) if doc.effective_from else None,
            'effective_to': str(doc.effective_to) if doc.effective_to else None,
            'scope_type': doc.scope_type, 'scope_rules': rules}


@router.get('/{document_id}/review-metadata')
def inspect_metadata(document_id: UUID, db: DB, _admin: Admin):
    doc = db.get(Document, document_id)
    if doc is None: raise HTTPException(404, 'Document not found')
    rows = db.scalars(select(DocumentScope).where(DocumentScope.document_id == doc.id)).all()
    return {'document_id': str(doc.id), 'status': doc.status, 'is_active': doc.is_active,
            'source_url': doc.source_url, 'category': doc.category,
            **snapshot(doc, [{'academic_year': r.academic_year, 'cohort': r.cohort,
                               'major_group': r.major_group, 'description': r.description} for r in rows])}


@router.post('/{document_id}/review-metadata')
def review_metadata(document_id: UUID, payload: MetadataReview, db: DB, admin: Admin):
    if not payload.confirmed_against_original:
        raise HTTPException(422, 'Check against official original document before changing metadata')
    doc = db.scalar(select(Document).where(Document.id == document_id).with_for_update())
    if doc is None: raise HTTPException(404, 'Document not found')
    if doc.status != 'ready':
        raise HTTPException(409, 'Only ready documents use metadata review; pending/failed use PATCH')
    if db.scalar(select(DocumentProcessingJob.id).where(
        DocumentProcessingJob.document_id == doc.id,
        DocumentProcessingJob.status.in_(('queued', 'processing'))).limit(1)):
        raise HTTPException(409, 'Document has running processing job')
    rules = db.scalars(select(DocumentScope).where(DocumentScope.document_id == doc.id)).all()
    previous = snapshot(doc, [
        {'academic_year': r.academic_year, 'cohort': r.cohort,
         'major_group': r.major_group, 'description': r.description} for r in rules])
    proposed = {
        'title': payload.title.strip(), 'document_number': (payload.document_number or '').strip() or None,
        'issued_at': str(payload.issued_at) if payload.issued_at else None,
        'effective_from': str(payload.effective_from) if payload.effective_from else None,
        'effective_to': str(payload.effective_to) if payload.effective_to else None,
        'scope_type': payload.scope_type, 'scope_rules': [r.model_dump() for r in payload.scope_rules],
    }
    changed = {k: {'before': previous[k], 'after': v} for k, v in proposed.items() if previous[k] != v}
    if not changed:
        raise HTTPException(409, 'No metadata changes to review')
    if doc.is_active and any(k in changed for k in ('effective_from', 'effective_to', 'scope_type', 'scope_rules')):
        raise HTTPException(409, 'Withdraw/deactivate this active document before revising effective dates or scope')
    doc.title = proposed['title']
    doc.document_number = proposed['document_number']
    doc.issued_at = payload.issued_at
    doc.effective_from = payload.effective_from
    doc.effective_to = payload.effective_to
    doc.scope_type = payload.scope_type
    if 'scope_rules' in changed:
        db.execute(delete(DocumentScope).where(DocumentScope.document_id == doc.id))
        for rule in payload.scope_rules:
            db.add(DocumentScope(document_id=doc.id, **rule.model_dump()))
    # Compact values + reviewer note in existing audit table; keep an immutable trail.
    evidence = json.dumps(changed, ensure_ascii=False, separators=(',', ':'), default=str)
    audit_note = payload.reviewer_note.strip() + ' | CHANGES ' + evidence
    if len(audit_note) > 2000:
        raise HTTPException(422, 'Metadata history is too long; shorten note and scope descriptions')
    db.add(RagPublicationDecision(document_id=doc.id, approved_by=admin.id,
        action='metadata_review', scope_type=doc.scope_type, reviewer_note=audit_note))
    db.commit()
    return {'document_id': str(doc.id), 'status': doc.status, 'is_active': doc.is_active,
            'scope_type': doc.scope_type, 'changed_fields': list(changed),
            'message': 'Metadata reviewed; source bytes and version remain unchanged'}


@router.get('/{document_id}/metadata-history')
def metadata_history(document_id: UUID, db: DB, _admin: Admin):
    doc = db.get(Document, document_id)
    if doc is None: raise HTTPException(404, 'Document not found')
    rows = db.scalars(select(RagPublicationDecision).where(
        RagPublicationDecision.document_id == document_id,
        RagPublicationDecision.action.in_(('scope_review', 'metadata_review')),
    ).order_by(RagPublicationDecision.created_at.desc()).limit(100)).all()
    return {'items': [{'action': r.action, 'reviewer_note': r.reviewer_note,
                      'approved_by': str(r.approved_by), 'created_at': r.created_at.isoformat()}
                      for r in rows]}
