from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from db_session import get_db
from models.entities import Document, User
from routers.auth import get_current_admin

DB = Annotated[Session, Depends(get_db)]
Admin = Annotated[User, Depends(get_current_admin)]

router = APIRouter(prefix="/admin/documents", tags=["Admin - Documents"])


class DocumentCreate(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    document_number: str | None = Field(default=None, max_length=100)
    category: str = Field(min_length=1, max_length=100)
    source_type: Literal["pdf", "docx", "pptx", "url", "text"]
    source_url: HttpUrl | None = None
    issued_at: date | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    scope_type: Literal["general", "specific", "unknown"] = "unknown"
    version_no: int = Field(default=1, ge=1)
    replaces_document_id: UUID | None = None

    @model_validator(mode="after")
    def check_values(self):
        if self.effective_from and self.effective_to:
            if self.effective_to < self.effective_from:
                raise ValueError("effective_to must not precede effective_from")
        if self.source_type == "url" and self.source_url is None:
            raise ValueError("source_url is required when source_type is url")
        return self


class DocumentPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    document_number: str | None = Field(default=None, max_length=100)
    category: str | None = Field(default=None, min_length=1, max_length=100)
    source_url: HttpUrl | None = None
    issued_at: date | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    scope_type: Literal["general", "specific", "unknown"] | None = None


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    document_number: str | None
    category: str
    source_type: str
    source_url: str | None
    issued_at: date | None
    effective_from: date | None
    effective_to: date | None
    scope_type: str
    version_no: int
    replaces_document_id: UUID | None
    status: str
    is_active: bool
    created_by: UUID | None
    created_at: datetime
    updated_at: datetime


def checked_dates(start: date | None, end: date | None):
    if start is not None and end is not None and end < start:
        raise HTTPException(status_code=422, detail="Invalid effective dates")


def load_document(db: Session, document_id: UUID) -> Document:
    document = db.get(Document, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Document not found")
    return document


@router.post("", response_model=DocumentOut, status_code=status.HTTP_201_CREATED)
def create_document(payload: DocumentCreate, db: DB, admin: Admin):
    if payload.replaces_document_id:
        previous = load_document(db, payload.replaces_document_id)
        if payload.version_no <= previous.version_no:
            raise HTTPException(status_code=422, detail="Version must increase")
    elif payload.version_no != 1:
        raise HTTPException(status_code=422, detail="First version must be 1")

    data = payload.model_dump(exclude={"source_url"})
    document = Document(
        **data,
        source_url=str(payload.source_url) if payload.source_url else None,
        created_by=admin.id,
        status="pending",
        is_active=False,
    )
    db.add(document)
    db.flush()
    # URL ingestion can be queued immediately after metadata creation.
    # The worker only fetches trusted university hosts (see trusted_web.py).
    if document.source_type == "url":
        from services.trusted_web import validate_trusted_https_url
        from models.entities import DocumentProcessingJob
        import os
        try:
            validate_trusted_https_url(document.source_url)
        except ValueError as exc:
            db.rollback()
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if os.getenv("AUTO_QUEUE_AFTER_UPLOAD", "false").lower() == "true":
            db.add(DocumentProcessingJob(
                document_id=document.id, requested_by=admin.id,
                job_type="ingest", status="queued"
            ))
            document.status = "processing"
    db.commit()
    db.refresh(document)
    return document


@router.get("", response_model=list[DocumentOut])
def list_documents(db: DB, _admin: Admin, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    query = select(Document).order_by(Document.created_at.desc()).offset(offset).limit(limit)
    return db.scalars(query).all()


@router.get("/{document_id}", response_model=DocumentOut)
def get_document(document_id: UUID, db: DB, _admin: Admin):
    return load_document(db, document_id)


@router.patch("/{document_id}", response_model=DocumentOut)
def patch_document(document_id: UUID, payload: DocumentPatch, db: DB, _admin: Admin):
    document = load_document(db, document_id)
    changes = payload.model_dump(exclude_unset=True)
    if document.status in ("pending", "failed"):
        pass  # Existing metadata-editing flow, unchanged.
    elif document.status == "ready" and not document.is_active:
        # Processed data must not silently change sources, dates, applicability
        # or web-publication metadata. Only a display correction is allowed.
        if document.category in ("web_tnut", "web_tuyen_sinh"):
            raise HTTPException(status_code=409, detail="Web metadata is read-only after processing; review the source/version")
        if not set(changes).issubset({"title", "document_number"}):
            raise HTTPException(status_code=409, detail="Ready inactive documents permit only title/document_number corrections. Scope/dates require separate review")
    else:
        raise HTTPException(status_code=409, detail="This document cannot be edited in its current state")
    for field in ("title", "category", "scope_type"):
        if field in changes and changes[field] is None:
            raise HTTPException(status_code=422, detail=f"{field} cannot be null")

    checked_dates(
        changes.get("effective_from", document.effective_from),
        changes.get("effective_to", document.effective_to),
    )
    if "source_url" in changes:
        changes["source_url"] = str(changes["source_url"]) if changes["source_url"] else None
    if document.source_type == "url" and changes.get("source_url", document.source_url) is None:
        raise HTTPException(status_code=422, detail="source_url is required")
    for name, value in changes.items():
        setattr(document, name, value)
    db.commit()
    db.refresh(document)
    return document