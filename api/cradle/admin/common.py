"""Shared pieces of the netops API: question outcomes, the people query, names and limits.

A question, everywhere in netops, is an assistant message whose outcome is answered, refused, flagged or
error: one row per question asked, with its metrics. Replies and clarify cards (greetings, help, "which
label?") are conversation, not questions, and are left out of every count. Outcomes group as:

    answered            -> answered (with sources)
    refused             -> not_in_documents
    flagged + safety    -> safety (question and person hidden in netops)
    flagged, otherwise  -> declined
    error               -> failed
"""

import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import (
    ColumnElement,
    Numeric,
    Select,
    and_,
    case,
    func,
    literal,
    not_,
    or_,
    select,
)
from sqlalchemy.orm import Session

from cradle.auth.avatars import url_for_viewer
from cradle.chat.quota import counted_question, midnight_utc
from cradle.core.config import Settings
from cradle.models import Conversation, DeletedQuestions, Message, User

CHICAGO = ZoneInfo("America/Chicago")
AVATARS = "/api/admin/avatars"
QUESTION_OUTCOMES = ("answered", "refused", "flagged", "error")
Outcome = Literal["answered", "not_in_documents", "safety", "declined", "failed"]
OUTCOME_KEYS: tuple[Outcome, ...] = ("answered", "not_in_documents", "safety", "declined", "failed")
Status = Literal["active", "at_limit", "suspended"]
TOO_MANY_READS = "Too many requests. Wait a minute and try again."


def reads_allowed(request: Request, admin: User) -> None:
    """Netops reads share the READS_PER_MINUTE allowance, checked before any lookup."""
    if not request.app.state.reads_throttle.allow(str(admin.id)):
        raise HTTPException(429, TOO_MANY_READS)


def is_question() -> ColumnElement[bool]:
    question: ColumnElement[bool] = and_(Message.role == "assistant", Message.outcome.in_(QUESTION_OUTCOMES))
    return question


PERSON_COUNTED = ("answered", "refused", "error")


def person_question() -> ColumnElement[bool]:
    """The one definition of a person's questions wherever netops names the person (users rows, person
    page, last seen): answered, refused or error. Flagged turns (safety and declined) are never counted
    against a named person, so a hidden row in recent questions cannot be traced back to anyone."""
    counted: ColumnElement[bool] = and_(Message.role == "assistant", Message.outcome.in_(PERSON_COUNTED))
    return counted


def outcome_of() -> ColumnElement[str]:
    """The netops outcome key of a question row (see the module docstring)."""
    return case(
        (Message.outcome == "answered", literal("answered")),
        (Message.outcome == "refused", literal("not_in_documents")),
        (
            and_(Message.outcome == "flagged", Message.metrics["moderation"].astext == "safety"),
            literal("safety"),
        ),
        (Message.outcome == "flagged", literal("declined")),
        else_=literal("failed"),
    )


def is_safety() -> ColumnElement[bool]:
    safety: ColumnElement[bool] = and_(
        Message.outcome == "flagged", Message.metrics["moderation"].astext == "safety"
    )
    return safety


def latency_ms() -> ColumnElement[Any]:
    latency: ColumnElement[Any] = Message.metrics["latency_ms"].astext.cast(Numeric)
    return latency


def cost_usd() -> ColumnElement[Any]:
    cost: ColumnElement[Any] = func.coalesce(Message.metrics["cost_usd"].astext.cast(Numeric), 0)
    return cost


def chicago_midnight(day: date) -> datetime:
    return datetime.combine(day, time(), tzinfo=CHICAGO)


def chicago_day() -> ColumnElement[date]:
    """The message's calendar day in Chicago. Group by it through a subquery column: the time zone name is
    a bound value, so the same expression written twice does not match in GROUP BY."""
    day: ColumnElement[date] = func.date(func.timezone("America/Chicago", Message.created_at))
    return day


def chicago_today() -> date:
    return datetime.now(CHICAGO).date()


def initials(name: str, email: str) -> str:
    words = [w for w in name.replace(".", " ").split() if w[:1].isalpha()]
    if len(words) >= 2:
        return (words[0][0] + words[-1][0]).upper()
    if words:
        return words[0][:2].upper()
    return email[:2].upper()


class PersonRef(BaseModel):
    """Someone named in a row: an actor in the audit log, an owner who added an admin."""

    id: uuid.UUID
    name: str
    email: str
    initials: str
    avatar_url: str | None


def person_ref(user: User | None) -> PersonRef | None:
    if user is None:
        return None
    return PersonRef(
        id=user.id,
        name=user.name,
        email=user.email,
        initials=initials(user.name, user.email),
        avatar_url=url_for_viewer(user.id, user.avatar_key, user.avatar_updated_at, AVATARS),
    )


def people_query(settings: Settings) -> Select[Any]:
    """User accounts with today's count, limit and status, and their last 7 days.

    Today's count is the one the daily cap enforces (chat/quota.py): counted questions since midnight UTC
    plus questions from conversations deleted today, so netops shows the number that refuses a question.
    """
    midnight = midnight_utc()
    used = (
        select(Conversation.user_id.label("user_id"), func.count(Message.id).label("n"))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(counted_question(), Message.created_at >= midnight)
        .group_by(Conversation.user_id)
        .subquery()
    )
    deleted = (
        select(DeletedQuestions.user_id.label("user_id"), DeletedQuestions.count.label("n"))
        .where(DeletedQuestions.day == midnight.date())
        .subquery()
    )
    week = (
        select(
            Conversation.user_id.label("user_id"),
            func.count(Message.id).label("n"),
            func.max(Message.created_at).label("last_question_at"),
        )
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(person_question(), Message.created_at >= datetime.now(UTC) - timedelta(days=7))
        .group_by(Conversation.user_id)
        .subquery()
    )
    used_today = (func.coalesce(used.c.n, 0) + func.coalesce(deleted.c.n, 0)).label("used_today")
    limit = func.coalesce(User.daily_question_limit, settings.daily_question_cap).label("day_limit")
    status = case(
        (not_(User.is_active), literal("suspended")),
        (used_today >= limit, literal("at_limit")),
        else_=literal("active"),
    ).label("status")
    # Latest sign in or latest counted question (never a flagged turn, which would reveal a hidden row).
    last_seen = func.greatest(User.last_login_at, week.c.last_question_at).label("last_seen")
    return (
        select(
            User.id,
            User.name,
            User.email,
            User.avatar_key,
            User.avatar_updated_at,
            User.created_at,
            User.daily_question_limit,
            used_today,
            limit,
            status,
            func.coalesce(week.c.n, 0).label("questions_7d"),
            last_seen,
        )
        .outerjoin(used, used.c.user_id == User.id)
        .outerjoin(deleted, deleted.c.user_id == User.id)
        .outerjoin(week, week.c.user_id == User.id)
        .where(User.kind == "user")
    )


def search_filter(q: str) -> ColumnElement[bool]:
    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{escaped}%"
    match: ColumnElement[bool] = or_(
        User.name.ilike(pattern, escape="\\"), User.email.ilike(pattern, escape="\\")
    )
    return match


def at_limit_count(db: Session, settings: Settings) -> int:
    people = people_query(settings).subquery()
    return int(
        db.execute(select(func.count()).select_from(people).where(people.c.status == "at_limit")).scalar_one()
    )
