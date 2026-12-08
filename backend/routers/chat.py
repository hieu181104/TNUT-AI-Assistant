import logging
import math
import re
import time
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, status
from openai import OpenAIError, RateLimitError
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from db_session import get_db
from models.entities import Conversation, Document, DocumentChunk, Message, MessageSource, MessageFeedback
from services.chat_security import issue_token, verify_token
from services.chat_context import needs_previous_context, resolve_question
from services.rag_llm import (
    is_list_question,
    AnswerResult,
    LLMConfigurationError,
    LLMResponseError,
    generate_answer,
)
from services.semantic_search import SearchContext, search_chunks
from services.rag_temporal import infer_historical_date, retrospective_window
from services.source_links import public_source_url

logger = logging.getLogger("uvicorn.error")
router = APIRouter(prefix="/chat", tags=["Public - Chat RAG"])
DB = Annotated[Session, Depends(get_db)]
GuestToken = Annotated[str, Header(alias="X-Conversation-Token", min_length=1, max_length=256)]
SESSION_LIFETIME = timedelta(days=7)


class SessionCreated(BaseModel):
    conversation_id: UUID
    access_token: str
    expires_at: datetime


class ChatRequest(BaseModel):
    conversation_id: UUID
    question: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=10)
    academic_year: str | None = Field(default=None, max_length=9)
    cohort: str | None = Field(default=None, max_length=20)
    major_group: str | None = Field(default=None, max_length=100)
    as_of: date | None = None  # Explicit historical query date, YYYY-MM-DD


class Citation(BaseModel):
    chunk_id: UUID
    document_id: UUID
    document_title: str
    document_number: str | None
    version_no: int
    page_number: int | None
    section_reference: str | None
    relevance_score: float | None
    source_url: str | None = None
    video_url: str | None = None


class ChatResponse(BaseModel):
    conversation_id: UUID
    user_message_id: UUID
    assistant_message_id: UUID
    answer: str
    answer_status: Literal["answered", "insufficient_context", "needs_clarification"]
    model_name: str | None
    response_time_ms: int
    sources: list[Citation]
    as_of: date | None = None


class MessageHistoryItem(BaseModel):
    message_id: UUID
    role: str
    content: str
    answer_status: str | None
    created_at: datetime
    sources: list[Citation]
    rating: int | None = None
    as_of: date | None = None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def owned_conversation(db: Session, conversation_id: UUID, token: str) -> Conversation:
    conv = db.get(Conversation, conversation_id)
    if (
        conv is None
        or not verify_token(token, conv.access_token_hash)
        or (conv.expires_at is not None and conv.expires_at <= utc_now())
    ):
        # Do not reveal whether the UUID exists or the token was wrong.
        raise HTTPException(status_code=404, detail="Conversation unavailable")
    return conv


def video_url_from_chunk(content: str) -> str | None:
    """Expose only a canonical, explicitly marked reference-video link."""
    if not isinstance(content, str) or not content.lstrip().startswith('[VIDEO_REFERENCE_ONLY]'):
        return None
    match = re.search(
        r'^Liên kết video YouTube 1: https://www\.youtube\.com/watch\?v=([A-Za-z0-9_-]{11})$',
        content, re.MULTILINE,
    )
    return f'https://www.youtube.com/watch?v={match.group(1)}' if match else None


def citations_for(db: Session, message_id: UUID) -> list[Citation]:
    stmt = (
        select(MessageSource, DocumentChunk, Document)
        .join(DocumentChunk, MessageSource.chunk_id == DocumentChunk.id)
        .join(Document, DocumentChunk.document_id == Document.id)
        .where(MessageSource.message_id == message_id)
        .order_by(MessageSource.citation_order.asc())
    )
    return [
        Citation(
            chunk_id=chunk.id,
            document_id=document.id,
            document_title=document.title,
            document_number=document.document_number,
            version_no=document.version_no,
            page_number=chunk.page_number,
            section_reference=chunk.section_reference,
            relevance_score=record.relevance_score,
            source_url=public_source_url(document.source_url),
            video_url=video_url_from_chunk(chunk.content),
        )
        for record, chunk, document in db.execute(stmt).all()
    ]


@router.post("/sessions", response_model=SessionCreated, status_code=status.HTTP_201_CREATED)
def create_guest_session(db: DB):
    token, hashed = issue_token()
    expiration = utc_now() + SESSION_LIFETIME
    conv = Conversation(
        user_id=None,
        access_token_hash=hashed,
        title=None,
        expires_at=expiration,
    )
    db.add(conv)
    db.commit()
    db.refresh(conv)
    return SessionCreated(conversation_id=conv.id, access_token=token, expires_at=expiration)


@router.post("/ask", response_model=ChatResponse)
def ask(payload: ChatRequest, db: DB, guest_token: GuestToken):
    started = time.perf_counter()
    conv = owned_conversation(db, payload.conversation_id, guest_token)
    question = payload.question.strip()
    if not question:
        raise HTTPException(status_code=422, detail="Question must not be blank")

    # Only ambiguous short follow-ups can inherit a few whitelisted attributes.
    # Previous assistant responses and raw previous prompts NEVER go to the LLM.
    previous_user_questions = []
    if needs_previous_context(question):
        previous_user_questions = db.scalars(
            select(Message.content)
            .where(Message.conversation_id == conv.id, Message.role == "user")
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(3)
        ).all()
    resolved = resolve_question(
        question, previous_user_questions,
        academic_year=payload.academic_year,
        cohort=payload.cohort,
        major_group=payload.major_group,
    )
    logger.info("Chat context: inherited=%s", ",".join(resolved.inherited_fields) or "none")
    today = datetime.now(timezone(timedelta(hours=7))).date()
    historical_date = payload.as_of or infer_historical_date(question, today)
    if historical_date and (historical_date > today or historical_date.year < 2000):
        raise HTTPException(status_code=422, detail='Historical date must be between 2000 and today')
    historical_window = (retrospective_window(question, resolved.academic_year, today)
                         if historical_date is None else None)
    ctx = SearchContext(
        as_of=historical_date,
        archive_window=historical_window,
        academic_year=resolved.academic_year,
        cohort=resolved.cohort,
        major_group=resolved.major_group,
    )
    listing = is_list_question(question)
    # Listing questions need more independent passages, not merely a larger
    # generation cap. The search layer bounds passages per document.
    hit_limit = max(payload.top_k, 10) if listing else payload.top_k
    hits = search_chunks(db, resolved.search_question, top_k=hit_limit,
                         context=ctx, list_mode=listing)
    retrieved_at = time.perf_counter()
    db.rollback()  # Close the read transaction before a potentially slow LLM request.

    llm_error = False
    rate_limited = False
    retry_after = None
    try:
        result = generate_answer(
            resolved.search_question,
            hits,
            [],  # No conversation turns are sent to the model.
            context={
                "academic_year": ctx.academic_year,
                "cohort": ctx.cohort,
                "major_group": ctx.major_group,
                "as_of": ctx.as_of.isoformat() if ctx.as_of else None,
                "retrospective_period": (
                    f"{historical_window[0]}..{historical_window[1]}"
                    if historical_window else None),
            },
        )
    except LLMConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except RateLimitError as exc:
        # Provider limits are per minute as well as per day. Do not retry the
        # entire prompt here or expose provider-account metadata to the client.
        logger.warning("LLM rate limited by provider (429); request not retried")
        rate_limited = True
        llm_error = True
        response = getattr(exc, "response", None)
        raw_retry = response.headers.get("retry-after") if response is not None else None
        try:
            retry_after = max(1, min(120, math.ceil(float(raw_retry))))
        except (TypeError, ValueError, OverflowError):
            retry_after = 5
        result = AnswerResult(
            answer="Dịch vụ AI đang chạm giới hạn token mỗi phút. Vui lòng thử lại sau ít phút.",
            answer_status="error", source_numbers=(), model_name=None,
        )
    except (OpenAIError, LLMResponseError, IndexError, ValueError):
        logger.exception("LLM generation failed (message content withheld)")
        llm_error = True
        result = AnswerResult(
            answer="Hệ thống đang gặp lỗi khi tạo câu trả lời. Vui lòng thử lại sau.",
            answer_status="error",
            source_numbers=(),
            model_name=None,
        )

    llm_finished_at = time.perf_counter()
    logger.info("RAG retrieval_ms=%d generation_ms=%d hits=%d",
                int((retrieved_at-started)*1000),
                int((llm_finished_at-retrieved_at)*1000), len(hits))
    duration = int((llm_finished_at - started) * 1000)
    user_msg = Message(conversation_id=payload.conversation_id, role="user", content=question)
    db.add(user_msg)
    db.flush()  # Obtain user_msg.id before linking the assistant response.

    assistant_msg = Message(
        conversation_id=payload.conversation_id,
        role="assistant",
        question_message_id=user_msg.id,
        content=result.answer,
        answer_status=result.answer_status,
        model_name=result.model_name,
        response_time_ms=duration,
        rag_as_of=historical_date,
    )
    db.add(assistant_msg)
    db.flush()

    for order, source_number in enumerate(result.source_numbers, start=1):
        hit = hits[source_number - 1]
        db.add(MessageSource(
            message_id=assistant_msg.id,
            chunk_id=hit.chunk_id,
            citation_order=order,
            relevance_score=hit.cosine_similarity,
        ))

    conv = db.get(Conversation, payload.conversation_id)
    conv.updated_at = utc_now()
    if not conv.title:
        conv.title = question[:255]
    db.commit()

    if rate_limited:
        raise HTTPException(
            status_code=429,
            detail="Dịch vụ AI đang giới hạn token mỗi phút; vui lòng thử lại sau.",
            headers={"Retry-After": str(retry_after or 5)},
        )
    if llm_error:
        raise HTTPException(status_code=502, detail="LLM failed; attempt recorded as error")

    citations = [
        Citation(
            chunk_id=hits[i - 1].chunk_id,
            document_id=hits[i - 1].document_id,
            document_title=hits[i - 1].document_title,
            document_number=hits[i - 1].document_number,
            version_no=hits[i - 1].version_no,
            page_number=hits[i - 1].page_number,
            section_reference=hits[i - 1].section_reference,
            relevance_score=hits[i - 1].cosine_similarity,
            source_url=public_source_url(hits[i - 1].source_url),
            video_url=video_url_from_chunk(hits[i - 1].content),
        )
        for i in result.source_numbers
    ]
    return ChatResponse(
        conversation_id=payload.conversation_id,
        user_message_id=user_msg.id,
        assistant_message_id=assistant_msg.id,
        answer=result.answer,
        answer_status=result.answer_status,
        model_name=result.model_name,
        response_time_ms=duration,
        sources=citations,
        as_of=historical_date,
    )


@router.get("/sessions/{conversation_id}/messages", response_model=list[MessageHistoryItem])
def get_history(conversation_id: UUID, db: DB, guest_token: GuestToken):
    owned_conversation(db, conversation_id, guest_token)
    messages = list(reversed(db.scalars(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(100)
    ).all()))
    # Fetch feedback only for messages owned by this authenticated conversation.
    ratings = dict(db.execute(
        select(MessageFeedback.message_id, MessageFeedback.rating).where(
            MessageFeedback.message_id.in_([m.id for m in messages])
        )
    ).all()) if messages else {}
    return [
        MessageHistoryItem(
            message_id=message.id,
            role=message.role,
            content=message.content,
            answer_status=message.answer_status,
            created_at=message.created_at,
            sources=citations_for(db, message.id) if message.role == "assistant" else [],
            rating=ratings.get(message.id),
            as_of=message.rag_as_of,
        )
        for message in messages
    ]