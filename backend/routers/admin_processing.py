from datetime import datetime
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from db_session import get_db
from models.entities import Document, DocumentProcessingJob, User
from routers.auth import get_current_admin

router = APIRouter(prefix="/admin", tags=["Admin - Processing"])
DB = Annotated[Session, Depends(get_db)]
Admin = Annotated[User, Depends(get_current_admin)]
BASE_DIR = Path(__file__).resolve().parent.parent
UPLOAD_DIR = (BASE_DIR / "storage" / "documents").resolve()


class ProcessingJobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    requested_by: UUID | None
    job_type: str
    status: str
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


def checked_file_path(document: Document) -> Path:
    """Resolve only files inside the known private upload directory."""
    if not document.storage_path or document.source_type not in ("pdf", "docx", "pptx", "text"):
        raise ValueError("Only uploaded PDF/DOCX/PPTX files or approved text snapshots can be processed")
    path = (BASE_DIR / document.storage_path).resolve()
    if not path.is_relative_to(UPLOAD_DIR):
        raise ValueError("Invalid document storage path")
    suffix = "txt" if document.source_type == "text" else document.source_type
    if path.suffix.lower() != f".{suffix}" or not path.is_file():
        raise ValueError("Uploaded document file is not available")
    return path


@router.post(
    "/documents/{document_id}/process",
    response_model=ProcessingJobOut,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_processing_job(document_id: UUID, db: DB, admin: Admin):
    document = db.scalar(
        select(Document).where(Document.id == document_id).with_for_update()
    )
    if document is None:
        raise HTTPException(404, "Document not found")
    # First-ingestion / retry mode: no live document version is reprocessed yet.
    if document.status not in ("pending", "failed") or document.is_active:
        raise HTTPException(409, "Only pending/failed inactive documents can be queued")
    try:
        if document.source_type == "url":
            from services.trusted_web import validate_trusted_https_url
            if not document.source_url:
                raise ValueError("Missing source_url")
            validate_trusted_https_url(document.source_url)
        else:
            checked_file_path(document)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc

    running_job = db.scalar(
        select(DocumentProcessingJob.id).where(
            DocumentProcessingJob.document_id == document_id,
            DocumentProcessingJob.status.in_(["queued", "processing"]),
        ).limit(1)
    )
    if running_job is not None:
        raise HTTPException(409, "This document already has a queued/processing job")

    job = DocumentProcessingJob(
        document_id=document.id,
        requested_by=admin.id,
        job_type="ingest",
        status="queued",
    )
    db.add(job)
    # Freeze metadata/upload edits while the job is queued.
    document.status = "processing"
    document.is_active = False
    db.commit()
    db.refresh(job)
    return job


@router.get("/processing-jobs/{job_id}", response_model=ProcessingJobOut)
def get_processing_job(job_id: UUID, db: DB, _admin: Admin):
    job = db.get(DocumentProcessingJob, job_id)
    if job is None:
        raise HTTPException(404, "Processing job not found")
    return job