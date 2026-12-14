"""Question rows for netops: GET /api/admin/questions/recent, the person page's recent questions, and the
Questions page (list, CSV export and detail).

A row is the assistant message (outcome and metrics) with the text of the question it answered: the
user message with the same request id in the same conversation. Safety responses hide both the person and
the question, on the server, so neither ever reaches the browser; declined turns follow the same rule and
show as safety.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy import ColumnElement, and_, case, func, literal, not_, or_, select
from sqlalchemy.orm import Session, aliased

from cradle.admin import router
from cradle.admin.common import (
    AVATARS,
    Outcome,
    PersonRef,
    initials,
    is_question,
    outcome_of,
    reads_allowed,
)
from cradle.admin.export import EXPORT_MAX, csv_response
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
            # Safety and declined (both flagged) are one rule, as on the Questions page: outcome safety, with
            # no person and no question.
            case((_flagged(), literal("safety")), else_=outcome_of()).label("outcome"),
            _flagged().label("safety"),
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


# The Questions page: GET /api/admin/questions, /questions/export.csv and /questions/{id}.
#
# One rule for flagged turns, safety and declined alike: they count under the Safety filter only, appear as
# a row with user and question null and outcome "safety", never match a search (so no count moves with a
# name or a phrase), are written to the CSV with a blank person and question, and their detail is 404.

PERIODS = (7, 14, 30)
ListFilter = Literal["all", "cited", "not_in_documents", "safety", "failed"]
ListOutcome = Literal["answered", "not_in_documents", "safety", "failed"]
NOT_FOUND = "Question not found."
FILTER_OUTCOMES: dict[str, str] = {
    "cited": "answered",
    "not_in_documents": "refused",
    "safety": "flagged",
    "failed": "error",
}


class QuestionCounts(BaseModel):
    all: int
    cited: int
    not_in_documents: int
    safety: int
    failed: int


class QuestionListRow(BaseModel):
    id: uuid.UUID
    at: datetime
    user: PersonRef | None  # null for safety
    question: str | None  # null for safety, or when the question row is gone
    outcome: ListOutcome
    sources: int
    latency_ms: int | None
    tokens: int
    cost_usd: float


class QuestionsPage(BaseModel):
    days: int
    counts: QuestionCounts  # per filter, after the search
    total: int
    limit: int
    offset: int
    rows: list[QuestionListRow]


def _flagged() -> ColumnElement[bool]:
    flagged: ColumnElement[bool] = Message.outcome == "flagged"
    return flagged


def _asked() -> Any:
    return aliased(Message)


def _question_text(chars: int | None) -> Any:
    """The user message this assistant message answered (same conversation and request id)."""
    asked = _asked()
    content = func.left(asked.content, chars) if chars else asked.content
    return (
        select(content)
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


def _period(days: int) -> ColumnElement[bool]:
    if days not in PERIODS:
        raise HTTPException(422, "Choose 7, 14 or 30 days.")
    where: ColumnElement[bool] = and_(
        is_question(), Message.created_at >= datetime.now(UTC) - timedelta(days=days)
    )
    return where


def _search(q: str) -> ColumnElement[bool]:
    """Name, email or question text; never a flagged turn."""
    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{escaped}%"
    asked = _asked()
    in_question = (
        select(asked.id)
        .where(
            asked.conversation_id == Message.conversation_id,
            asked.request_id == Message.request_id,
            asked.role == "user",
            asked.content.ilike(pattern, escape="\\"),
        )
        .correlate(Message)
        .exists()
    )
    match: ColumnElement[bool] = and_(
        not_(_flagged()),
        or_(User.name.ilike(pattern, escape="\\"), User.email.ilike(pattern, escape="\\"), in_question),
    )
    return match


def _scope(days: int, q: str) -> ColumnElement[bool]:
    where = _period(days)
    if q.strip():
        where = and_(where, _search(q.strip()))
    return where


def _list_outcome() -> ColumnElement[str]:
    return case(
        (Message.outcome == "answered", literal("answered")),
        (Message.outcome == "refused", literal("not_in_documents")),
        (_flagged(), literal("safety")),
        else_=literal("failed"),
    )


def _counts(db: Session, where: ColumnElement[bool]) -> QuestionCounts:
    row = db.execute(
        select(
            func.count(Message.id),
            *(func.count(Message.id).filter(Message.outcome == FILTER_OUTCOMES[k]) for k in FILTER_OUTCOMES),
        )
        .join(Conversation, Conversation.id == Message.conversation_id)
        .join(User, User.id == Conversation.user_id)
        .where(where)
    ).one()
    return QuestionCounts(all=row[0], cited=row[1], not_in_documents=row[2], safety=row[3], failed=row[4])


def _list_rows(db: Session, where: ColumnElement[bool], limit: int, offset: int) -> list[Any]:
    sources = case(
        (func.jsonb_typeof(Message.citations) == "array", func.jsonb_array_length(Message.citations)),
        else_=0,
    )
    # A flagged turn's question text is never even selected.
    question = case((_flagged(), None), else_=_question_text(QUESTION_CHARS))
    return list(
        db.execute(
            select(
                Message.id,
                Message.created_at,
                _list_outcome().label("outcome"),
                _flagged().label("hidden"),
                sources.label("sources"),
                Message.metrics["latency_ms"].astext.label("latency_ms"),
                Message.metrics["input_tokens"].astext.label("input_tokens"),
                Message.metrics["output_tokens"].astext.label("output_tokens"),
                Message.metrics["cost_usd"].astext.label("cost_usd"),
                question.label("question"),
                User.id.label("user_id"),
                User.name,
                User.email,
                User.avatar_key,
                User.avatar_updated_at,
            )
            .join(Conversation, Conversation.id == Message.conversation_id)
            .join(User, User.id == Conversation.user_id)
            .where(where)
            .order_by(Message.created_at.desc(), Message.id)
            .limit(limit)
            .offset(offset)
        ).all()
    )


def _int(value: Any) -> int | None:
    number = _number(value)
    return int(number) if number is not None else None


def _list_row(r: Any) -> QuestionListRow:
    hidden = bool(r.hidden)
    return QuestionListRow(
        id=r.id,
        at=r.created_at,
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
        latency_ms=_int(r.latency_ms),
        tokens=(_int(r.input_tokens) or 0) + (_int(r.output_tokens) or 0),
        cost_usd=round(_number(r.cost_usd) or 0.0, 6),
    )


def _filtered(where: ColumnElement[bool], name: ListFilter) -> ColumnElement[bool]:
    if name == "all":
        return where
    return and_(where, Message.outcome == FILTER_OUTCOMES[name])


@router.get("/questions")
def list_questions(
    request: Request,
    days: int = Query(14),
    filter: ListFilter = "all",
    q: str = Query("", max_length=200),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0, le=100_000),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> QuestionsPage:
    reads_allowed(request, admin)
    where = _scope(days, q)
    counts = _counts(db, where)
    rows = _list_rows(db, _filtered(where, filter), limit, offset)
    return QuestionsPage(
        days=days,
        counts=counts,
        total=getattr(counts, filter),
        limit=limit,
        offset=offset,
        rows=[_list_row(r) for r in rows],
    )


@router.get("/questions/export.csv")
def export_questions(
    request: Request,
    days: int = Query(14),
    filter: ListFilter = "all",
    q: str = Query("", max_length=200),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> Response:
    """The same rows as the page, newest first, at most 10,000."""
    reads_allowed(request, admin)
    rows = [_list_row(r) for r in _list_rows(db, _filtered(_scope(days, q), filter), EXPORT_MAX, 0)]
    return csv_response(
        f"cradle-questions-{days}-days.csv",
        ["time_utc", "person", "email", "question", "outcome", "sources", "latency_ms", "tokens", "cost_usd"],
        (
            [
                row.at.astimezone(UTC).isoformat(),
                row.user.name if row.user else "",
                row.user.email if row.user else "",
                row.question or "",
                row.outcome,
                row.sources,
                "" if row.latency_ms is None else row.latency_ms,
                row.tokens,
                f"{row.cost_usd:.6f}",
            ]
            for row in rows
        ),
    )


class Source(BaseModel):
    n: int
    document_title: str
    section: str | None
    page: int | None


class Timing(BaseModel):
    """Milliseconds from stored metrics; null where an older answer did not store the stage."""

    safety_ms: int | None
    search_ms: int | None
    write_ms: int | None
    total_ms: int | None


class QuestionDetail(BaseModel):
    id: uuid.UUID
    at: datetime
    user: PersonRef
    question: str | None
    answer: str
    outcome: Literal["answered", "not_in_documents", "failed"]
    sources: list[Source]
    timing: Timing
    model: str | None
    tokens_in: int | None
    tokens_out: int | None
    cost_usd: float
    request_id: str | None
    documents_searched: int | None


def _sources(citations: Any) -> list[Source]:
    out: list[Source] = []
    if not isinstance(citations, list):
        return out
    for i, item in enumerate(citations, start=1):
        if not isinstance(item, dict):
            continue
        n = _int(item.get("number"))
        out.append(
            Source(
                n=n if n is not None else i,
                document_title=str(item.get("document_title") or ""),
                section=str(item["section"]) if item.get("section") else None,
                page=_int(item.get("page_start")),
            )
        )
    return out


def timing_of(metrics: dict[str, Any]) -> Timing:
    safety = _int(metrics.get("safety_ms"))
    search = _int(metrics.get("retrieval_ms"))
    total = _int(metrics.get("latency_ms"))
    write = None
    if safety is not None and search is not None and total is not None:
        write = max(0, total - safety - search)
    return Timing(safety_ms=safety, search_ms=search, write_ms=write, total_ms=total)


@router.get("/questions/{question_id}")
def question_detail(
    question_id: uuid.UUID,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> QuestionDetail:
    """The full question and answer. Safety and declined turns are 404, as an unknown id is."""
    reads_allowed(request, admin)
    found = db.execute(
        select(Message, User, _question_text(None).label("question"))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .join(User, User.id == Conversation.user_id)
        .where(Message.id == question_id, is_question(), not_(_flagged()))
    ).first()
    if found is None:
        raise HTTPException(404, NOT_FOUND)
    message, owner, question = found
    metrics = message.metrics if isinstance(message.metrics, dict) else {}
    outcome: Literal["answered", "not_in_documents", "failed"] = (
        "answered"
        if message.outcome == "answered"
        else "not_in_documents"
        if message.outcome == "refused"
        else "failed"
    )
    model = metrics.get("answer_model") or metrics.get("model")  # "model": the answer call, older rows
    return QuestionDetail(
        id=message.id,
        at=message.created_at,
        user=PersonRef(
            id=owner.id,
            name=owner.name,
            email=owner.email,
            initials=initials(owner.name, owner.email),
            avatar_url=url_for_viewer(owner.id, owner.avatar_key, owner.avatar_updated_at, AVATARS),
        ),
        question=question,
        answer=message.content,
        outcome=outcome,
        sources=_sources(message.citations),
        timing=timing_of(metrics),
        model=str(model) if model else None,
        tokens_in=_int(metrics.get("input_tokens")),
        tokens_out=_int(metrics.get("output_tokens")),
        cost_usd=round(_number(metrics.get("cost_usd")) or 0.0, 6),
        request_id=message.request_id,
        documents_searched=_int(metrics.get("documents_searched")),
    )
