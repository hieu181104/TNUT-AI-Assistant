from datetime import datetime, timedelta, timezone
from typing import Annotated
from uuid import UUID
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from db_session import get_db
from models.entities import (
    Document,
    DocumentChunk,
    DocumentProcessingJob,
    DocumentScope,
    User,
)
from routers.auth import get_current_admin
from services.rag_history import write_event

router = APIRouter(prefix="/admin/documents", tags=["Admin - Document Lifecycle"])
DB = Annotated[Session, Depends(get_db)]
Admin = Annotated[User, Depends(get_current_admin)]
VN_TZ = timezone(timedelta(hours=7))


class LifecycleResult(BaseModel):
    document_id: UUID
    title: str
    status: str
    is_active: bool
    active_chunks: int
    message: str


def get_locked_document(db: Session, document_id: UUID) -> Document:
    document = db.scalar(
        select(Document).where(Document.id == document_id).with_for_update()
    )
    if document is None:
        raise HTTPException(status_code=404, detail="Document not found")
    return document


def active_chunk_count(db: Session, document_id: UUID) -> int:
    return db.scalar(
        select(func.count()).select_from(DocumentChunk).where(
            DocumentChunk.document_id == document_id,
            DocumentChunk.is_active.is_(True),
        )
    ) or 0


def response(db: Session, doc: Document, message: str) -> LifecycleResult:
    return LifecycleResult(
        document_id=doc.id,
        title=doc.title,
        status=doc.status,
        is_active=doc.is_active,
        active_chunks=active_chunk_count(db, doc.id),
        message=message,
    )


def ensure_no_running_jobs(db: Session, document_id: UUID) -> None:
    current_job = db.scalar(
        select(DocumentProcessingJob.id)
        .where(
            DocumentProcessingJob.document_id == document_id,
            DocumentProcessingJob.status.in_(("queued", "processing")),
        )
        .limit(1)
    )
    if current_job is not None:
        raise HTTPException(
            status_code=409,
            detail="Document has a queued or processing job",
        )


@router.post("/{document_id}/activate", response_model=LifecycleResult)
def activate_document(document_id: UUID, db: DB, _admin: Admin):
    document = get_locked_document(db, document_id)
    if document.category in ("web_tnut", "web_tuyen_sinh") or (document.source_url and
        urlsplit(document.source_url).hostname in
        ("tnut.edu.vn", "www.tnut.edu.vn", "admission.tnut.edu.vn") and
        document.storage_path and "web_" in document.storage_path):
        raise HTTPException(409, "Web documents require explicit /admin/rag-publication/{id}/publish review")
    if document.status != "ready":
        raise HTTPException(409, "Only ready documents can be activated")

    ensure_no_running_jobs(db, document_id)

    today = datetime.now(VN_TZ).date()
    if document.effective_from and document.effective_from > today:
        raise HTTPException(409, "Document is not effective yet")
    if document.effective_to and document.effective_to < today:
        raise HTTPException(409, "Document has expired")

    if document.scope_type == "unknown":
        raise HTTPException(409, "Document scope must be verified before activation")
    if document.scope_type == "specific":
        scopes = db.scalars(
            select(DocumentScope).where(DocumentScope.document_id == document_id)
        ).all()
        fields = ("academic_year", "cohort", "major_group")
        if not scopes or any(
            not any((getattr(s, f) or "").strip() for f in fields)
            for s in scopes
        ):
            raise HTTPException(
                409,
                "Specific-scope documents need non-empty scope rules",
            )
    elif document.scope_type == "general":
        if db.scalar(
            select(DocumentScope.id)
            .where(DocumentScope.document_id == document_id)
            .limit(1)
        ) is not None:
            raise HTTPException(409, "General document should not have scope rules")
    else:
        raise HTTPException(409, "Invalid document scope type")

    # Avoid publishing both an old version and its direct replacement.
    if document.replaces_document_id is not None:
        previous = db.get(Document, document.replaces_document_id)
        if previous is not None and previous.is_active:
            raise HTTPException(
                409,
                "Deactivate the previous document version first",
            )

    successful_job = db.scalar(
        select(DocumentProcessingJob)
        .where(
            DocumentProcessingJob.document_id == document_id,
            DocumentProcessingJob.status == "success",
        )
        .order_by(
            DocumentProcessingJob.finished_at.desc(),
            DocumentProcessingJob.created_at.desc(),
        )
        .limit(1)
    )
    if successful_job is None:
        raise HTTPException(409, "No successful processing job was found")

    has_chunks = db.scalar(
        select(DocumentChunk.id)
        .where(
            DocumentChunk.document_id == document_id,
            DocumentChunk.processing_job_id == successful_job.id,
        )
        .limit(1)
    )
    if has_chunks is None:
        raise HTTPException(409, "No chunks were found for the successful job")

    # Keep all obsolete chunks inactive; activate only this successful job.
    db.execute(
        update(DocumentChunk)
        .where(DocumentChunk.document_id == document_id)
        .values(is_active=False)
    )
    db.execute(
        update(DocumentChunk)
        .where(
            DocumentChunk.document_id == document_id,
            DocumentChunk.processing_job_id == successful_job.id,
        )
        .values(is_active=True)
    )
    document.is_active = True
    write_event(db, document, "activate", actor=_admin.id)
    db.commit()
    return response(db, document, "Document activated for RAG")


@router.post("/{document_id}/deactivate", response_model=LifecycleResult)
def deactivate_document(document_id: UUID, db: DB, _admin: Admin):
    document = get_locked_document(db, document_id)
    if document.category in ('web_tnut', 'web_tuyen_sinh'):
        raise HTTPException(409, 'Use /admin/rag-publication/{id}/withdraw with reviewer note')
    db.execute(
        update(DocumentChunk)
        .where(DocumentChunk.document_id == document_id)
        .values(is_active=False)
    )
    document.is_active = False
    write_event(db, document, "deactivate", actor=_admin.id)
    # status remains ready, so the same version may be activated later.
    db.commit()
    return response(db, document, "Document deactivated; historical data retained")


@router.delete("/{document_id}", response_model=LifecycleResult)
@router.post("/{document_id}/archive", response_model=LifecycleResult)
def archive_document(document_id: UUID, db: DB, _admin: Admin):
    document = get_locked_document(db, document_id)
    if document.category in ('web_tnut', 'web_tuyen_sinh') and document.is_active:
        raise HTTPException(409, 'Withdraw active Web RAG document with reviewer note before archiving')
    ensure_no_running_jobs(db, document_id)

    db.execute(
        update(DocumentChunk)
        .where(DocumentChunk.document_id == document_id)
        .values(is_active=False)
    )
    was_active = document.is_active
    document.is_active = False
    if was_active:
        write_event(db, document, "deactivate", actor=_admin.id)
    document.status = "archived"
    # Do not delete documents, files, chunks, jobs, or historical citations.
    db.commit()
    return response(db, document, "Document archived without deleting history")
