import argparse
import os
import time
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import select, update

from db_session import SessionLocal
from models.entities import Document, DocumentChunk, DocumentProcessingJob, DocumentScope
from routers.admin_processing import checked_file_path
from services.document_parser import extract_chunks, extract_url_chunks
from services.embedding_service import embed_texts
from services.rag_history import write_event

VN_TZ = timezone(timedelta(hours=7))


def utcnow():
    return datetime.now(timezone.utc)


def claim_job() -> UUID | None:
    with SessionLocal.begin() as db:
        job = db.scalar(
            select(DocumentProcessingJob)
            .where(DocumentProcessingJob.status == "queued")
            .order_by(DocumentProcessingJob.created_at, DocumentProcessingJob.id)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if job is None:
            return None
        document = db.get(Document, job.document_id, with_for_update=True)
        job.status = "processing"
        job.started_at = utcnow()
        if document is not None:
            document.status = "processing"
            document.is_active = False
        return job.id


def eligible_for_auto_publish(db, doc: Document) -> tuple[bool, str]:
    if os.getenv("AUTO_PUBLISH_AFTER_INGEST", "false").lower() != "true":
        return False, "auto-publish disabled"
    if doc.status != "ready":
        return False, "document not ready"
    today = datetime.now(VN_TZ).date()
    if doc.effective_from and doc.effective_from > today:
        return False, "document not yet effective"
    if doc.effective_to and doc.effective_to < today:
        return False, "document expired"
    if doc.scope_type not in ("general", "specific"):
        return False, "unknown scope"
    scopes = db.scalars(select(DocumentScope).where(DocumentScope.document_id == doc.id)).all()
    if doc.scope_type == "general" and scopes:
        return False, "general document has unexpected scope records"
    if doc.scope_type == "specific":
        fields = ("academic_year", "cohort", "major_group")
        if not scopes or any(not any((getattr(s, f) or "").strip() for f in fields) for s in scopes):
            return False, "specific document lacks valid scope records"
    if doc.replaces_document_id:
        old = db.get(Document, doc.replaces_document_id)
        if old is not None and old.is_active:
            return False, "previous document version still active"
    return True, "passed publication checks"


def process_job(job_id: UUID) -> tuple[bool, str]:
    with SessionLocal() as db:
        job = db.get(DocumentProcessingJob, job_id)
        if job is None:
            raise RuntimeError("Job missing")
        document = db.get(Document, job.document_id)
        if document is None:
            raise RuntimeError("Document missing")
        document_id = document.id
        source_type = document.source_type
        if source_type == "url":
            if not document.source_url:
                raise ValueError("source_url is required")
            url = document.source_url
        else:
            path = checked_file_path(document)

    chunks = extract_url_chunks(url) if source_type == "url" else extract_chunks(path, source_type)
    print(f"Extracted {len(chunks)} text chunks")
    vectors = embed_texts([chunk.content for chunk in chunks])
    if len(vectors) != len(chunks):
        raise RuntimeError("Embedding count does not match chunk count")

    with SessionLocal.begin() as db:
        job = db.get(DocumentProcessingJob, job_id, with_for_update=True)
        document = db.get(Document, document_id, with_for_update=True)
        if job is None or document is None or job.status != "processing":
            raise RuntimeError("Job was modified during processing")
        # First ingestion; a new document version is required for a replacement.
        exists_chunk = db.scalar(
            select(DocumentChunk.id)
            .where(DocumentChunk.document_id == document_id).limit(1)
        )
        if exists_chunk is not None:
            raise RuntimeError("This first-ingestion version already contains chunks")

        document.status = "ready"
        minimum = int(os.getenv("MIN_AUTO_PUBLISH_CHARS", "100"))
        if sum(len(c.content) for c in chunks) < minimum:
            publish, reason = False, "extracted content too short for automatic publication"
        else:
            publish, reason = eligible_for_auto_publish(db, document)
        db.add_all([
            DocumentChunk(
                document_id=document_id,
                processing_job_id=job_id,
                chunk_index=i,
                content=chunk.content,
                embedding=vector,
                page_number=chunk.page_number,
                section_reference=None,
                is_active=publish,
            )
            for i, (chunk, vector) in enumerate(zip(chunks, vectors))
        ])
        document.is_active = publish
        if publish:
            write_event(db, document, 'activate')
        job.status = "success"
        job.finished_at = utcnow()
    return publish, reason


def fail_job(job_id: UUID, error: Exception):
    message = f"{type(error).__name__}: {str(error)}"[:500]
    with SessionLocal.begin() as db:
        job = db.get(DocumentProcessingJob, job_id, with_for_update=True)
        if job is None or job.status != "processing":
            return
        doc = db.get(Document, job.document_id, with_for_update=True)
        job.status = "failed"
        job.error_message = message
        job.finished_at = utcnow()
        if doc is not None:
            doc.status = "failed"
            doc.is_active = False


def run_once() -> bool:
    job_id = claim_job()
    if job_id is None:
        return False
    print(f"Processing job: {job_id}", flush=True)
    try:
        published, reason = process_job(job_id)
    except Exception as exc:
        fail_job(job_id, exc)
        print(f"Job failed: {type(exc).__name__}: {exc}", flush=True)
        return True
    print(f"Job succeeded; published={published} ({reason})", flush=True)
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--loop", action="store_true", help="Keep polling the queue")
    parser.add_argument("--interval", type=float, default=5.0)
    args = parser.parse_args()
    if not args.loop:
        if not run_once():
            print("No queued jobs found")
        return
    try:
        while True:
            if not run_once():
                time.sleep(max(1.0, args.interval))
    except KeyboardInterrupt:
        print("Worker stopped")


if __name__ == "__main__":
    main()
