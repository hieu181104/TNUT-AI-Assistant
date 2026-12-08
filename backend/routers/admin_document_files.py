from hashlib import sha256
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4
from zipfile import BadZipFile, LargeZipFile, ZipFile

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from db_session import get_db
from models.entities import Document, User
from routers.auth import get_current_admin


router = APIRouter(prefix="/admin/documents", tags=["Admin - Document Files"])

DB = Annotated[Session, Depends(get_db)]
Admin = Annotated[User, Depends(get_current_admin)]

BASE_DIR = Path(__file__).resolve().parent.parent
UPLOAD_DIR = BASE_DIR / "storage" / "documents"
MAX_FILE_SIZE = 20 * 1024 * 1024  # 20 MiB
CHUNK_SIZE = 1024 * 1024
ALLOWED_TYPES = {".pdf": "pdf", ".docx": "docx", ".pptx": "pptx"}


class UploadResult(BaseModel):
    document_id: UUID
    file_size: int
    sha256: str
    status: str
    is_active: bool
    message: str


@router.post(
    "/{document_id}/upload",
    response_model=UploadResult,
    status_code=status.HTTP_200_OK,
)
def upload_document_file(
    document_id: UUID,
    file: Annotated[UploadFile, File(description="PDF, DOCX or PPTX (max 20 MiB)")],
    db: DB,
    _admin: Admin,
):
    # The client-supplied filename is only used to identify the extension;
    # never construct a filesystem path from it.
    extension = Path(file.filename or "").suffix.lower()
    source_type = ALLOWED_TYPES.get(extension)
    if source_type is None:
        raise HTTPException(415, "Only .pdf, .docx and .pptx files are accepted")

    # Lock the row while checking whether a file is already associated.
    document = db.scalar(
        select(Document).where(Document.id == document_id).with_for_update()
    )
    if document is None:
        raise HTTPException(404, "Document not found")
    if document.source_type != source_type:
        raise HTTPException(
            409,
            f"Document source_type must be '{source_type}' for this file",
        )
    if document.status not in ("pending", "failed"):
        raise HTTPException(409, "Cannot upload while document is processed or archived")
    if document.storage_path is not None:
        raise HTTPException(
            409,
            "A file is already associated with this document; create a new document version",
        )

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    saved_path = UPLOAD_DIR / f"{uuid4().hex}{extension}"
    file_size = 0
    digest = sha256()

    try:
        with saved_path.open("xb") as output:
            first_chunk = True
            while True:
                chunk = file.file.read(CHUNK_SIZE)
                if not chunk:
                    break
                if first_chunk:
                    first_chunk = False
                    if source_type == "pdf" and not chunk.startswith(b"%PDF-"):
                        raise HTTPException(415, "Invalid PDF file signature")
                    if source_type in ("docx", "pptx") and not chunk.startswith(b"PK"):
                        raise HTTPException(415, "Invalid Office ZIP file signature")

                file_size += len(chunk)
                if file_size > MAX_FILE_SIZE:
                    raise HTTPException(413, "File exceeds the 20 MiB limit")
                output.write(chunk)
                digest.update(chunk)

        if file_size == 0:
            raise HTTPException(422, "The uploaded file is empty")

        if source_type in ("docx", "pptx"):
            try:
                with ZipFile(saved_path) as archive:
                    required = "word/document.xml" if source_type == "docx" else "ppt/presentation.xml"
                    files = archive.infolist()
                    # Enforce both limits before decompression (ZIP bomb guard).
                    if len(files) > 2000 or sum(f.file_size for f in files) > 100 * 1024 * 1024:
                        raise HTTPException(413, "Office document expands beyond safe limits")
                    if required not in archive.namelist():
                        raise HTTPException(415, "Invalid Office document structure")
            except (BadZipFile, LargeZipFile) as exc:
                raise HTTPException(415, "Invalid Office ZIP archive") from exc

        # Store a relative path. Do not expose the upload directory publicly.
        document.storage_path = saved_path.relative_to(BASE_DIR).as_posix()
        document.status = "pending"
        document.is_active = False
        # Optional automatic ingestion. A worker must run separately.
        auto_queue = __import__("os").getenv("AUTO_QUEUE_AFTER_UPLOAD", "false").lower() == "true"
        if auto_queue:
            from models.entities import DocumentProcessingJob
            db.add(DocumentProcessingJob(
                document_id=document.id,
                requested_by=_admin.id,
                job_type="ingest",
                status="queued",
            ))
            document.status = "processing"
        db.commit()

        return UploadResult(
            document_id=document.id,
            file_size=file_size,
            sha256=digest.hexdigest(),
            status=document.status,
            is_active=document.is_active,
            message="File stored and ingestion queued." if auto_queue else "File stored. Start ingestion via /process.",
        )
    except Exception:
        db.rollback()
        saved_path.unlink(missing_ok=True)
        raise
    finally:
        file.file.close()