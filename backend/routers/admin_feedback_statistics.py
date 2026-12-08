from datetime import datetime, time, timedelta, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session, aliased

from db_session import get_db
from models.entities import Message, MessageFeedback, User
from routers.auth import get_current_admin

router = APIRouter(prefix="/admin/statistics/feedback", tags=["Admin - Feedback Statistics"])
DB = Annotated[Session, Depends(get_db)]
Admin = Annotated[User, Depends(get_current_admin)]


class RatingOverview(BaseModel):
    days: int | None
    from_utc: datetime | None
    rated_answers: int
    average_rating: float | None
    rating_distribution: dict[str, int]
    low_rating_max: int
    low_rated_count: int
    commented_feedback: int


class LowRatedItem(BaseModel):
    feedback_id: UUID
    conversation_id: UUID
    assistant_message_id: UUID
    question_message_id: UUID | None
    question: str | None
    assistant_answer: str
    answer_status: str | None
    rating: int
    comment: str | None
    feedback_created_at: datetime


class LowRatedResponse(BaseModel):
    total: int
    offset: int
    limit: int
    max_rating: int
    items: list[LowRatedItem]


def utc_day_start(days: int) -> datetime:
    """Đầu ngày UTC, tính cả hôm nay là ngày thứ nhất."""
    today_utc = datetime.now(timezone.utc).date()
    start_day = today_utc - timedelta(days=days - 1)
    return datetime.combine(start_day, time.min, tzinfo=timezone.utc)


@router.get("/overview", response_model=RatingOverview)
def feedback_overview(
    admin: Admin,
    db: DB,
    days: int | None = Query(default=None, ge=1, le=3650),
    low_rating_max: int = Query(default=2, ge=1, le=5),
):
    """Đếm các câu trả lời đã được đánh giá (mặc định toàn bộ lịch sử)."""
    start = utc_day_start(days) if days is not None else None
    feedback = MessageFeedback
    answer = Message
    criteria = [answer.role == "assistant"]
    if start is not None:
        criteria.append(feedback.created_at >= start)

    rating_rows = db.execute(
        select(feedback.rating, func.count(feedback.id))
        .select_from(feedback)
        .join(answer, feedback.message_id == answer.id)
        .where(*criteria)
        .group_by(feedback.rating)
    ).all()

    counts: dict[str, int] = {str(r): 0 for r in range(1, 6)}
    for rating, amount in rating_rows:
        counts[str(rating)] = int(amount)

    total = sum(counts.values())
    weighted_total = sum(int(rating) * amount for rating, amount in counts.items())
    low_count = sum(amount for rating, amount in counts.items() if int(rating) <= low_rating_max)

    commented = db.scalar(
        select(func.count(feedback.id))
        .select_from(feedback)
        .join(answer, feedback.message_id == answer.id)
        .where(
            *criteria,
            feedback.comment.is_not(None),
            func.length(func.trim(feedback.comment)) > 0,
        )
    ) or 0

    return RatingOverview(
        days=days,
        from_utc=start,
        rated_answers=total,
        average_rating=round(weighted_total / total, 2) if total else None,
        rating_distribution=counts,
        low_rating_max=low_rating_max,
        low_rated_count=low_count,
        commented_feedback=int(commented),
    )


@router.get("/low-rated", response_model=LowRatedResponse)
def low_rated_feedback(
    admin: Admin,
    db: DB,
    days: int | None = Query(default=None, ge=1, le=3650),
    max_rating: int = Query(default=2, ge=1, le=5),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
):
    """Liệt kê đánh giá thấp và câu hỏi nếu liên kết tồn tại.

    Câu trả lời cũ không có question_message_id vẫn xuất hiện,
    với question = null; không ghép cặp theo timestamp.
    """
    start = utc_day_start(days) if days is not None else None
    answer = aliased(Message)
    question = aliased(Message)
    fb = MessageFeedback

    # JOIN với tin nhắn assistant; OUTER JOIN câu hỏi để không làm mất
    # phản hồi cũ chưa có liên kết question_message_id.
    detail_query = (
        select(fb, answer, question)
        .select_from(fb)
        .join(answer, fb.message_id == answer.id)
        .outerjoin(
            question,
            and_(
                answer.question_message_id == question.id,
                question.role == "user",
                question.conversation_id == answer.conversation_id,
            ),
        )
    )
    filters = [answer.role == "assistant", fb.rating <= max_rating]
    if start is not None:
        filters.append(fb.created_at >= start)

    total = db.scalar(
        select(func.count(fb.id))
        .select_from(fb)
        .join(answer, fb.message_id == answer.id)
        .where(*filters)
    ) or 0

    records = db.execute(
        detail_query
        .where(*filters)
        .order_by(fb.rating.asc(), fb.created_at.desc(), fb.id.desc())
        .offset(offset)
        .limit(limit)
    ).all()

    items = [
        LowRatedItem(
            feedback_id=record.id,
            conversation_id=assistant.conversation_id,
            assistant_message_id=assistant.id,
            question_message_id=question_msg.id if question_msg is not None else None,
            question=question_msg.content if question_msg is not None else None,
            assistant_answer=assistant.content,
            answer_status=assistant.answer_status,
            rating=record.rating,
            comment=record.comment,
            feedback_created_at=record.created_at,
        )
        for record, assistant, question_msg in records
    ]

    return LowRatedResponse(
        total=int(total),
        offset=offset,
        limit=limit,
        max_rating=max_rating,
        items=items,
    )
