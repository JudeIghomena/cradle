"""GET /api/admin/overview: the netops home page.

The period is the last N complete days in Chicago time, ending yesterday, and the previous period is the
N days before it. Every figure comes from stored messages (questions as defined in admin/common.py), their
metrics, users and documents, in a handful of grouped queries bounded by the messages_created index.
Conversations are deleted after CONVERSATION_RETENTION_DAYS (30), so for 30 days the previous period is
mostly gone and its figures undercount (Architecture.md, known limits).
"""

import uuid
from datetime import date, timedelta
from typing import Any

from fastapi import Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import Integer, String, and_, case, cast, distinct, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from cradle.admin import router
from cradle.admin.common import (
    OUTCOME_KEYS,
    Outcome,
    at_limit_count,
    chicago_day,
    chicago_midnight,
    chicago_today,
    cost_usd,
    is_question,
    latency_ms,
    outcome_of,
    reads_allowed,
)
from cradle.auth.deps import require_admin
from cradle.core.config import Settings, get_settings
from cradle.core.db import get_db
from cradle.models import Conversation, Document, Message, User

Day = date
PERIODS = (7, 14, 30)
HIST_STEP_MS = 500
HIST_BINS = 12  # the last bin holds everything from 5.5 s up
TOP_DOCUMENTS = 4
BUSIEST_LOOKBACK_DAYS = 365


class Greeting(BaseModel):
    yesterday_questions: int
    yesterday_busiest: bool  # more questions than any earlier day in the last 365
    users_at_limit_today: int  # the cap's day, midnight UTC
    failed_yesterday: int


class Card(BaseModel):
    value: float | None
    previous: float | None
    # One value per day of the period, oldest first (null on a day with nothing to measure). Empty for
    # spend_per_question_usd.
    spark: list[float | None] = []


class Cards(BaseModel):
    questions: Card
    active_users: Card
    cited_share: Card  # 0 to 1, null with no questions
    median_answer_ms: Card
    spend_usd: Card
    spend_per_question_usd: Card


class DayPoint(BaseModel):
    date: Day
    questions: int
    previous_date: Day
    previous: int


class AnswerTimes(BaseModel):
    step_ms: int
    bins: list[int]
    median_ms: float | None
    p95_ms: float | None


class TopDocument(BaseModel):
    id: uuid.UUID
    title: str
    citations: int
    pages: int | None


class Overview(BaseModel):
    days: int
    start: date  # first day of the period
    end: date  # last day of the period (yesterday, Chicago)
    environment: str
    greeting: Greeting
    cards: Cards
    per_day: list[DayPoint]
    outcomes: dict[Outcome, int]
    heatmap: list[list[int]]  # 7 rows Monday to Sunday, 12 two hour blocks from 00:00, Chicago time
    answer_times: AnswerTimes
    top_documents: list[TopDocument]


def _ratio(numerator: float, denominator: float, digits: int = 4) -> float | None:
    return round(numerator / denominator, digits) if denominator else None


@router.get("/overview")
def overview(
    request: Request,
    days: int = Query(14),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Overview:
    reads_allowed(request, admin)
    if days not in PERIODS:
        raise HTTPException(422, "Some fields are missing or not valid.")
    today = chicago_today()
    end_day = today - timedelta(days=1)
    start_day = today - timedelta(days=days)
    previous_day = today - timedelta(days=2 * days)
    end = chicago_midnight(today)
    start = chicago_midnight(start_day)
    previous_start = chicago_midnight(previous_day)
    yesterday = chicago_midnight(end_day)

    local = func.timezone("America/Chicago", Message.created_at)
    current = Message.created_at >= start
    window = and_(Message.created_at >= previous_start, Message.created_at < end)
    # Every question in both periods, with its derived columns named. Grouping happens on these names in
    # outer queries: the expressions carry bound values, so GROUP BY could not match them written twice.
    asked = (
        select(
            Message.created_at.label("at"),
            chicago_day().label("day"),
            outcome_of().label("outcome"),
            (func.extract("isodow", local) - 1).cast(Integer).label("weekday"),
            func.floor(func.extract("hour", local) / 2).cast(Integer).label("block"),
            # LEAST ignores nulls, so a question without a latency is kept out of the bins explicitly.
            case(
                (latency_ms().is_(None), None),
                else_=func.least(func.floor(latency_ms() / HIST_STEP_MS), HIST_BINS - 1),
            )
            .cast(Integer)
            .label("bin"),
            latency_ms().label("latency"),
            Conversation.user_id.label("user_id"),
        )
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(is_question(), window)
        .subquery()
    )
    in_period = asked.c.at >= start

    # Questions per day and outcome, both periods.
    grouped = db.execute(
        select(asked.c.day, asked.c.outcome, func.count())
        .group_by(asked.c.day, asked.c.outcome)
        .limit(2 * days * len(OUTCOME_KEYS) + 10)
    ).all()
    per_date: dict[date, int] = {}
    outcomes: dict[Outcome, int] = dict.fromkeys(OUTCOME_KEYS, 0)
    answered_previous = 0
    failed_yesterday = 0
    for d, outcome, count in grouped:
        per_date[d] = per_date.get(d, 0) + count
        if d >= start_day:
            outcomes[outcome] += count
        elif outcome == "answered":
            answered_previous += count
        if d == end_day and outcome == "failed":
            failed_yesterday += count
    questions_now = sum(outcomes.values())
    questions_previous = sum(n for d, n in per_date.items() if d < start_day)

    joined = (
        select(
            func.count(distinct(Conversation.user_id)).filter(current),
            func.count(distinct(Conversation.user_id)).filter(Message.created_at < start),
        )
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(is_question(), window)
    )
    active_now, active_previous = db.execute(joined).one()

    percentile = func.percentile_cont(0.5).within_group(latency_ms())
    median_now, median_previous, p95_now = db.execute(
        select(
            percentile.filter(current),
            percentile.filter(Message.created_at < start),
            func.percentile_cont(0.95).within_group(latency_ms()).filter(current),
        ).where(is_question(), window, Message.metrics.has_key("latency_ms"))
    ).one()

    spend_now, spend_previous = db.execute(
        select(
            func.coalesce(func.sum(cost_usd()).filter(current), 0),
            func.coalesce(func.sum(cost_usd()).filter(Message.created_at < start), 0),
        ).where(Message.role == "assistant", window)
    ).one()

    # Sparklines: one value per day of the period for each card.
    daily = {
        d: (users, answered, median)
        for d, users, answered, median in db.execute(
            select(
                asked.c.day,
                func.count(distinct(asked.c.user_id)),
                func.count().filter(asked.c.outcome == "answered"),
                func.percentile_cont(0.5).within_group(asked.c.latency),
            )
            .where(in_period)
            .group_by(asked.c.day)
            .limit(days + 1)
        ).all()
    }
    costs = (
        select(chicago_day().label("day"), cost_usd().label("cost"))
        .where(Message.role == "assistant", current, Message.created_at < end)
        .subquery()
    )
    daily_spend = dict(
        db.execute(select(costs.c.day, func.sum(costs.c.cost)).group_by(costs.c.day).limit(days + 1)).all()
    )
    period = [start_day + timedelta(days=i) for i in range(days)]
    spark_questions = [float(per_date.get(d, 0)) for d in period]
    spark_users = [float(daily[d][0]) if d in daily else 0.0 for d in period]
    spark_cited = [_ratio(daily[d][1], per_date.get(d, 0)) if d in daily else None for d in period]
    spark_median = [_round(daily[d][2]) if d in daily else None for d in period]
    spark_spend = [round(float(daily_spend.get(d) or 0), 6) for d in period]

    bins = [0] * HIST_BINS
    for b, count in db.execute(
        select(asked.c.bin, func.count())
        .where(in_period, asked.c.bin.is_not(None))
        .group_by(asked.c.bin)
        .limit(HIST_BINS)
    ).all():
        if b is not None and 0 <= b < HIST_BINS:
            bins[b] += count

    heatmap = [[0] * 12 for _ in range(7)]
    for w, b, count in db.execute(
        select(asked.c.weekday, asked.c.block, func.count())
        .where(in_period)
        .group_by(asked.c.weekday, asked.c.block)
        .limit(7 * 12)
    ).all():
        heatmap[w][b] = count

    element = func.jsonb_array_elements(Message.citations, type_=JSONB)
    cited = (
        select(Message.id.label("message_id"), element["document_id"].astext.label("document_id"))
        .where(
            Message.role == "assistant",
            current,
            Message.created_at < end,
            func.jsonb_typeof(Message.citations) == "array",
        )
        .subquery()
    )
    citations = func.count(distinct(cited.c.message_id))
    top = db.execute(
        select(Document.id, Document.title, Document.page_count, citations)
        .join(cited, cast(Document.id, String) == cited.c.document_id)
        .where(Document.visibility == "shared")  # the shared library only; private uploads are not named
        .group_by(Document.id, Document.title, Document.page_count)
        .order_by(citations.desc(), Document.title)
        .limit(TOP_DOCUMENTS)
    ).all()

    busiest_before = db.execute(
        select(func.max(_daily_counts(yesterday, BUSIEST_LOOKBACK_DAYS).c.n))
    ).scalar_one()
    yesterday_questions = per_date.get(end_day, 0)

    return Overview(
        days=days,
        start=start_day,
        end=end_day,
        environment=settings.environment,
        greeting=Greeting(
            yesterday_questions=yesterday_questions,
            yesterday_busiest=yesterday_questions > 0 and yesterday_questions > (busiest_before or 0),
            users_at_limit_today=at_limit_count(db, settings),
            failed_yesterday=failed_yesterday,
        ),
        cards=Cards(
            questions=Card(value=questions_now, previous=questions_previous, spark=spark_questions),
            active_users=Card(value=active_now, previous=active_previous, spark=spark_users),
            cited_share=Card(
                value=_ratio(outcomes["answered"], questions_now),
                previous=_ratio(answered_previous, questions_previous),
                spark=spark_cited,
            ),
            median_answer_ms=Card(
                value=_round(median_now), previous=_round(median_previous), spark=spark_median
            ),
            spend_usd=Card(
                value=round(float(spend_now), 6),
                previous=round(float(spend_previous), 6),
                spark=spark_spend,
            ),
            spend_per_question_usd=Card(
                value=_ratio(float(spend_now), questions_now, 6),
                previous=_ratio(float(spend_previous), questions_previous, 6),
            ),
        ),
        per_day=[
            DayPoint(
                date=start_day + timedelta(days=i),
                questions=per_date.get(start_day + timedelta(days=i), 0),
                previous_date=previous_day + timedelta(days=i),
                previous=per_date.get(previous_day + timedelta(days=i), 0),
            )
            for i in range(days)
        ],
        outcomes=outcomes,
        heatmap=heatmap,
        answer_times=AnswerTimes(
            step_ms=HIST_STEP_MS, bins=bins, median_ms=_round(median_now), p95_ms=_round(p95_now)
        ),
        top_documents=[
            TopDocument(id=i, title=title, citations=n, pages=pages) for i, title, pages, n in top
        ],
    )


def _round(value: Any) -> float | None:
    return round(float(value), 1) if value is not None else None


def _daily_counts(before: Any, lookback_days: int) -> Any:
    """Questions per Chicago day for the lookback days before `before` (the busiest day check)."""
    days = (
        select(chicago_day().label("d"))
        .where(
            is_question(),
            Message.created_at < before,
            Message.created_at >= before - timedelta(days=lookback_days),
        )
        .subquery()
    )
    return select(days.c.d, func.count().label("n")).group_by(days.c.d).subquery()
