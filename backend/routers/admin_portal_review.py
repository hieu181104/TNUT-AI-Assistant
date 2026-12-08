from datetime import date
from typing import Annotated, Literal
from uuid import UUID
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select, delete
from sqlalchemy.orm import Session

from db_session import get_db
from models.entities import Document, DocumentProcessingJob, DocumentScope, RagPublicationDecision, User
from routers.auth import get_current_admin

router = APIRouter(prefix="/admin/documents", tags=["Admin - Portal Review"])
DB = Annotated[Session, Depends(get_db)]
Admin = Annotated[User, Depends(get_current_admin)]


# Portal articles are stored as: PDF (Drive/Portal file or scanned images), "text" (HTML-only
# article), docx / pptx (--include-office). All of them are imported inactive with
# scope_type='unknown' and must pass the same admin scope review before activation.
PORTAL_SOURCE_TYPES = frozenset({"pdf", "text", "docx", "pptx"})


def is_portal_document(source_type: str | None, source_url: str | None) -> bool:
    try:
        hostname = (urlsplit(source_url or "").hostname or "").lower()
    except ValueError:
        return False
    return source_type in PORTAL_SOURCE_TYPES and hostname == "portal.tnut.edu.vn"


class PortalScopeRule(BaseModel):
    academic_year: str | None = Field(default=None, max_length=9)
    cohort: str | None = Field(default=None, max_length=20)
    major_group: str | None = Field(default=None, max_length=100)
    description: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def nonempty(self):
        if not any((v or '').strip() for v in (self.academic_year, self.cohort, self.major_group)):
            raise ValueError('Each specific rule must include academic year, cohort or major group')
        return self


class ReviewPortalPDF(BaseModel):
    scope_type: Literal["general", "specific"]
    scope_rules: list[PortalScopeRule] = Field(default_factory=list, max_length=30)
    reviewer_note: str = Field(min_length=15, max_length=500)
    issued_at: date | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    confirmed_against_original: bool = Field(
        description="Admin checked the extracted text, dates, document number and applicability against the original Portal article/file"
    )

    @model_validator(mode="after")
    def check_dates(self):
        if self.effective_from and self.effective_to and self.effective_to < self.effective_from:
            raise ValueError("effective_to must not precede effective_from")
        if self.scope_type == 'specific' and not self.scope_rules:
            raise ValueError('Specific scope requires at least one rule')
        if self.scope_type == 'general' and self.scope_rules:
            raise ValueError('General scope must not contain specific rules')
        return self


@router.post("/{document_id}/verify-portal-ocr")
def verify_portal_ocr(document_id: UUID, payload: ReviewPortalPDF, db: DB, _admin: Admin):
    if not payload.confirmed_against_original:
        raise HTTPException(422, "Confirm that the OCR text was checked against the original PDF")
    doc = db.scalar(select(Document).where(Document.id == document_id).with_for_update())
    if not doc:
        raise HTTPException(404, "Document not found")
    if not is_portal_document(doc.source_type, doc.source_url):
        raise HTTPException(409, "Only Portal documents (PDF, article text, DOCX, PPTX) can use this review endpoint")
    if doc.status != "ready" or doc.is_active:
        raise HTTPException(409, "Document must be ready and inactive for scope review")
    if db.scalar(select(DocumentProcessingJob.id).where(
        DocumentProcessingJob.document_id == doc.id,
        DocumentProcessingJob.status.in_(("queued", "processing")),
    ).limit(1)) is not None:
        raise HTTPException(409, "Document has an unfinished processing job")
    db.execute(delete(DocumentScope).where(DocumentScope.document_id == doc.id))
    for rule in payload.scope_rules:
        db.add(DocumentScope(document_id=doc.id, **rule.model_dump()))
    doc.scope_type = payload.scope_type
    if payload.issued_at is not None:
        doc.issued_at = payload.issued_at
    doc.effective_from = payload.effective_from
    doc.effective_to = payload.effective_to
    db.add(RagPublicationDecision(document_id=doc.id, approved_by=_admin.id,
        action='scope_review', scope_type=payload.scope_type,
        reviewer_note=payload.reviewer_note.strip()))
    db.commit()
    return {
        "document_id": str(doc.id), "status": doc.status,
        "is_active": doc.is_active, "scope_type": doc.scope_type,
        "issued_at": doc.issued_at, "effective_from": doc.effective_from,
        "effective_to": doc.effective_to,
        "scope_rules": [rule.model_dump() for rule in payload.scope_rules],
        "next_step": "Use existing /admin/documents/{document_id}/activate after reviewing dates",
    }
