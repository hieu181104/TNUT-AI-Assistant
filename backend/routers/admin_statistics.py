from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import Date, cast, func, select
from sqlalchemy.orm import Session, aliased

from db_session import get_db
from models.entities import Message, User
from routers.auth import get_current_admin

router = APIRouter(prefix="/admin/statistics", tags=["Admin - Statistics"])
DB = Annotated[Session, Depends(get_db)]
Admin = Annotated[User, Depends(get_current_admin)]


class OverviewResponse(BaseModel):
    days: int
    from_utc: datetime
    questions: int
    assistant_responses: int
    answered: int
    insufficient_context: int
    needs_clarification: int
    errors: int
    other_statuses: int
    average_response_time_ms: float | None
    legacy_unlinked_responses: int


class UnansweredItem(BaseModel):
    conversation_id: UUID
    question_message_id: UUID
    assistant_message_id: UUID
    question: str
    assistant_answer: str
    asked_at: datetime
    answered_at: datetime


class UnansweredResponse(BaseModel):
    total: int
    offset: int
    limit: int
    items: list[UnansweredItem]


class DayStats(BaseModel):
    date: date
    questions: int = 0
    assistant_responses: int = 0
    answered: int = 0
    insufficient_context: int = 0
    needs_clarification: int = 0
    errors: int = 0


def utc_day_start(days: int) -> datetime:
    """Start of the UTC day, counting today as day 1."""
    today = datetime.now(timezone.utc).date()
    return datetime.combine(today - timedelta(days=days - 1), time.min, tzinfo=timezone.utc)


@router.get("/overview", response_model=OverviewResponse)
def overview(
    admin: Admin, db: DB,
    days: int = Query(default=30, ge=1, le=365),
):
    start = utc_day_start(days)
    questions = db.scalar(
        select(func.count(Message.id)).where(Message.role == "user", Message.created_at >= start)
    ) or 0

    counts = dict(db.execute(
        select(Message.answer_status, func.count(Message.id))
        .where(Message.role == "assistant", Message.created_at >= start)
        .group_by(Message.answer_status)
    ).all())
    count_for = lambda status: int(counts.get(status, 0))
    response_count = sum(counts.values())
    known = {"answered", "insufficient_context", "needs_clarification", "error"}

    avg = db.scalar(
        select(func.avg(Message.response_time_ms)).where(
            Message.role == "assistant",
            Message.created_at >= start,
            Message.response_time_ms.is_not(None),
        )
    )
    unlinked = db.scalar(
        select(func.count(Message.id)).where(
            Message.role == "assistant",
            Message.created_at >= start,
            Message.question_message_id.is_(None),
        )
    ) or 0

    return OverviewResponse(
        days=days,
        from_utc=start,
        questions=int(questions),
        assistant_responses=int(response_count),
        answered=count_for("answered"),
        insufficient_context=count_for("insufficient_context"),
        needs_clarification=count_for("needs_clarification"),
        errors=count_for("error"),
        other_statuses=int(sum(v for k, v in counts.items() if k not in known)),
        average_response_time_ms=round(float(avg), 1) if avg is not None else None,
        legacy_unlinked_responses=int(unlinked),
    )


@router.get("/unanswered", response_model=UnansweredResponse)
def unanswered(
    admin: Admin, db: DB,
    days: int = Query(default=30, ge=1, le=365),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
):
    """Only confirmed question/answer links; never infer pairs by timestamps."""
    start = utc_day_start(days)
    answer = aliased(Message)
    question = aliased(Message)
    criteria = (
        answer.role == "assistant",
        answer.answer_status == "insufficient_context",
        answer.created_at >= start,
        question.role == "user",
        question.conversation_id == answer.conversation_id,
    )
    linked = answer.question_message_id == question.id

    total = db.scalar(
        select(func.count(answer.id))
        .select_from(answer).join(question, linked)
        .where(*criteria)
    ) or 0
    pairs = db.execute(
        select(answer, question)
        .select_from(answer).join(question, linked)
        .where(*criteria)
        .order_by(answer.created_at.desc(), answer.id.desc())
        .offset(offset).limit(limit)
    ).all()
    return UnansweredResponse(
        total=int(total), offset=offset, limit=limit,
        items=[UnansweredItem(
            conversation_id=a.conversation_id,
            question_message_id=q.id,
            assistant_message_id=a.id,
            question=q.content,
            assistant_answer=a.content,
            asked_at=q.created_at,
            answered_at=a.created_at,
        ) for a, q in pairs],
    )


@router.get("/daily", response_model=list[DayStats])
def daily(
    admin: Admin, db: DB,
    days: int = Query(default=7, ge=1, le=90),
):
    start = utc_day_start(days)
    day_expr = cast(func.timezone("UTC", Message.created_at), Date)
    rows = db.execute(
        select(day_expr, Message.role, Message.answer_status, func.count(Message.id))
        .where(Message.created_at >= start)
        .group_by(day_expr, Message.role, Message.answer_status)
    ).all()
    dates = [start.date() + timedelta(days=i) for i in range(days)]
    result = {d: DayStats(date=d) for d in dates}
    for d, role, state, n in rows:
        if d not in result:
            continue
        s = result[d]
        if role == "user":
            s.questions += n
        elif role == "assistant":
            s.assistant_responses += n
            if state in {"answered", "insufficient_context", "needs_clarification", "error"}:
                setattr(s, state if state != "error" else "errors", getattr(s, state if state != "error" else "errors") + n)
    return [result[d] for d in dates]
