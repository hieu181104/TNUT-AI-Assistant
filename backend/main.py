import logging
import os
import threading

from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from database import engine
from routers import auth
from routers import admin_documents
from routers import admin_document_files
from routers import admin_processing
from routers import admin_document_lifecycle
from routers import admin_search
from routers import chat
from routers import admin_statistics
from routers import chat_feedback
from routers import admin_feedback_statistics
from routers import admin_portal_review
from routers import admin_web_review
from routers import admin_rag_publication
from routers import admin_metadata_review

logger = logging.getLogger("uvicorn.error")


def _warmup_embedding() -> None:
    try:
        from services.embedding_service import warmup

        warmup()
    except Exception:  # noqa: BLE001 - a failed warm-up must never stop the API
        logger.exception("Embedding warm-up failed; the model will load on the first question")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Background thread: the API accepts requests immediately while BGE-M3 loads.
    # Disable with EMBEDDING_WARMUP=false in backend/.env.
    if os.getenv("EMBEDDING_WARMUP", "true").strip().lower() not in ("0", "false", "no", "off"):
        threading.Thread(target=_warmup_embedding, name="embedding-warmup", daemon=True).start()
    yield


app = FastAPI(
    lifespan=lifespan,
    title="TNUT AI Assistant API",
    description="Backend API cho he thong tro ly AI TNUT",
    version="1.0.0",
)

app.include_router(auth.router)
app.include_router(admin_documents.router)
app.include_router(admin_document_files.router)
app.include_router(admin_processing.router)
app.include_router(admin_document_lifecycle.router)
app.include_router(admin_search.router)
app.include_router(chat.router)
app.include_router(admin_statistics.router)
app.include_router(chat_feedback.router)
app.include_router(admin_feedback_statistics.router)
app.include_router(admin_portal_review.router)
app.include_router(admin_web_review.router)
app.include_router(admin_rag_publication.router)
app.include_router(admin_metadata_review.router)

@app.get("/")
def home():
    return {
        "message": "Welcome to TNUT AI Assistant API"
    }


@app.get("/health/db")
def check_database():
    try:
        with engine.connect() as connection:
            pgvector_version = connection.execute(
                text(
                    "SELECT extversion FROM pg_extension "
                    "WHERE extname = 'vector'"
                )
            ).scalar_one_or_none()

        return {
            "status": "ok",
            "database": "connected",
            "pgvector_version": pgvector_version,
        }

    except SQLAlchemyError:
        raise HTTPException(
            status_code=503,
            detail="Database connection unavailable",
        )
