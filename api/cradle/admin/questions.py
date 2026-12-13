"""Question rows for netops: GET /api/admin/questions/recent and the person page's recent questions.

A row is the assistant message (outcome and metrics) with the text of the question it answered: the
user message with the same request id in the same conversation. Safety responses hide both the person and
the question, on the server, so neither ever reaches the browser.
"""

import uuid
from datetime import datetime
from typing import Any

from fastapi import Depends, Query, Request
from pydantic import BaseModel
from sqlalchemy import ColumnElement, case, func, select
from sqlalchemy.orm import Session, aliased

from cradle.admin import router
from cradle.admin.common import (
    AVATARS,
    Outcome,
    PersonRef,
    initials,
    is_question,
    is_safety,
    outcome_of,
    reads_allowed,
)
from cradle.auth.avatars import url_for_viewer
from cradle.auth.deps import require_admin
from cradle.core.db import get_db
from cradle.models import Conversation, Message, User

QUESTION_CHARS = 500


class QuestionRow(BaseModel):
    id: uuid.UUID
    user: PersonRef | None  # null for a safety response
    question: str | None  # null for a safety response, or when the question row is gone
    outcome: Outcome
    sources: int
    latency_ms: int | None
    cost_usd: float
    created_at: datetime


class RecentQuestions(BaseModel):
    rows: list[QuestionRow]
    total: int
    limit: int
    offset: int


def question_rows(db: Session, where: ColumnElement[bool], limit: int, offset: int) -> list[QuestionRow]:
    asked = aliased(Message)
    question_text = (
        select(func.left(asked.content, QUESTION_CHARS))
        .where(
            asked.conversation_id == Message.conversation_id,
            asked.request_id == Message.request_id,
            asked.role == "user",
        )
        .order_by(asked.created_at.desc())
        .limit(1)
        .correlate(Message)
        .scalar_subquery()
    )
    sources = case(
        (func.jsonb_typeof(Message.citations) == "array", func.jsonb_array_length(Message.citations)),
        else_=0,
    )
    rows = db.execute(
        select(
            Message.id,
            Message.created_at,
            outcome_of().label("outcome"),
            is_safety().label("safety"),
            sources.label("sources"),
            Message.metrics["latency_ms"].astext.label("latency_ms"),
            Message.metrics["cost_usd"].astext.label("cost_usd"),
            question_text.label("question"),
            User.id.label("user_id"),
            User.name,
            User.email,
            User.avatar_key,
            User.avatar_updated_at,
        )
        .join(Conversation, Conversation.id == Message.conversation_id)
        .join(User, User.id == Conversation.user_id)
        .where(is_question(), where)
        .order_by(Message.created_at.desc(), Message.id)
        .limit(limit)
        .offset(offset)
    ).all()
    return [_row(r) for r in rows]


def _number(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None


def _row(r: Any) -> QuestionRow:
    hidden = bool(r.safety)
    latency = _number(r.latency_ms)
    return QuestionRow(
        id=r.id,
        user=None
        if hidden
        else PersonRef(
            id=r.user_id,
            name=r.name,
            email=r.email,
            initials=initials(r.name, r.email),
            avatar_url=url_for_viewer(r.user_id, r.avatar_key, r.avatar_updated_at, AVATARS),
        ),
        question=None if hidden else r.question,
        outcome=r.outcome,
        sources=int(r.sources),
        latency_ms=int(latency) if latency is not None else None,
        cost_usd=round(_number(r.cost_usd) or 0.0, 6),
        created_at=r.created_at,
    )


@router.get("/questions/recent")
def recent_questions(
    request: Request,
    limit: int = Query(5, ge=1, le=50),
    offset: int = Query(0, ge=0, le=100_000),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> RecentQuestions:
    reads_allowed(request, admin)
    always: ColumnElement[bool] = Message.id.is_not(None)
    total = db.execute(select(func.count(Message.id)).where(is_question())).scalar_one()
    return RecentQuestions(
        rows=question_rows(db, always, limit, offset), total=int(total), limit=limit, offset=offset
    )
