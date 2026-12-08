from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from db_session import get_db
from models.entities import Message, MessageFeedback
from routers.chat import owned_conversation

router = APIRouter(prefix="/chat", tags=["Public - Feedback"])
DB = Annotated[Session, Depends(get_db)]
GuestToken = Annotated[
    str,
    Header(alias="X-Conversation-Token", min_length=1, max_length=256),
]


class FeedbackCreate(BaseModel):
    conversation_id: UUID
    rating: int = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=1000)


class FeedbackResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    message_id: UUID
    rating: int
    comment: str | None
    created_at: datetime


def require_owned_assistant_message(
    db: Session,
    conversation_id: UUID,
    message_id: UUID,
    token: str,
) -> Message:
    # Verify the token first so neither another user's messages nor
    # conversation existence can be learned from message UUIDs.
    owned_conversation(db, conversation_id, token)
    message = db.get(Message, message_id)
    if (
        message is None
        or message.conversation_id != conversation_id
        or message.role != "assistant"
    ):
        raise HTTPException(status_code=404, detail="Assistant message unavailable")
    return message


@router.post(
    "/messages/{message_id}/feedback",
    response_model=FeedbackResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_feedback(
    message_id: UUID,
    payload: FeedbackCreate,
    db: DB,
    guest_token: GuestToken,
):
    require_owned_assistant_message(db, payload.conversation_id, message_id, guest_token)

    existing = db.scalar(
        select(MessageFeedback).where(MessageFeedback.message_id == message_id)
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail="This answer already has feedback")

    cleaned_comment = payload.comment.strip() if payload.comment is not None else None
    record = MessageFeedback(
        message_id=message_id,
        rating=payload.rating,
        comment=cleaned_comment or None,
    )
    db.add(record)
    try:
        db.commit()
    except IntegrityError as exc:
        # Covers concurrent requests racing to insert the same message_id,
        # which also has a UNIQUE constraint in PostgreSQL.
        db.rollback()
        raise HTTPException(
            status_code=409, detail="This answer already has feedback"
        ) from exc
    db.refresh(record)
    return record


@router.get(
    "/messages/{message_id}/feedback",
    response_model=FeedbackResponse,
)
def get_feedback(
    message_id: UUID,
    conversation_id: UUID,
    db: DB,
    guest_token: GuestToken,
):
    require_owned_assistant_message(db, conversation_id, message_id, guest_token)
    record = db.scalar(
        select(MessageFeedback).where(MessageFeedback.message_id == message_id)
    )
    if record is None:
        raise HTTPException(status_code=404, detail="Feedback not found")
    return record
