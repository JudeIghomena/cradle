"""The daily question cap: one count, one limit, used by POST /api/chat and GET /api/me.

A greeting, a help request, a thank you, or a question answered with "which label do you mean?" uses no
search and no answer call, so it does not count. The chat stream marks such a question's own row as free
once its reply is stored (metrics.free on the user message, written by the server, never by the browser);
a question still running, failed or stopped has no mark and counts. Free turns are themselves limited to
FREE_TURNS_PER_DAY per person per UTC day (deleted conversations included); past that a greeting counts
like a question.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, and_, func, not_, select
from sqlalchemy.orm import Session

from cradle.core.config import Settings
from cradle.models import Conversation, DeletedQuestions, Message, User


def midnight_utc() -> datetime:
    return datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


def lock_user(db: Session, user_id: uuid.UUID) -> None:
    """The same row lock chat takes before counting the daily cap, so a delete, a question and an External
    check never race on one person's counts. Held until the transaction ends."""
    db.execute(select(User.id).where(User.id == user_id).with_for_update())


FREE_KEY = "free"


def counted_question() -> ColumnElement[bool]:
    """A user message that counts toward the cap. Shared with the delete path, so deleting a conversation
    carries only its counted questions into the tally."""
    counted: ColumnElement[bool] = and_(Message.role == "user", not_(Message.metrics.has_key(FREE_KEY)))
    return counted


def free_question() -> ColumnElement[bool]:
    """A user message marked free: a reply or clarify turn within the day's free allowance."""
    free: ColumnElement[bool] = and_(Message.role == "user", Message.metrics.has_key(FREE_KEY))
    return free


def free_turns_today(db: Session, user_id: uuid.UUID) -> int:
    """Free turns since midnight UTC, including ones in conversations deleted since."""
    midnight = midnight_utc()
    stored: int = db.execute(
        select(func.count(Message.id))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(Conversation.user_id == user_id, free_question(), Message.created_at >= midnight)
    ).scalar_one()
    deleted = db.execute(
        select(DeletedQuestions.free).where(
            DeletedQuestions.user_id == user_id, DeletedQuestions.day == midnight.date()
        )
    ).scalar_one_or_none()
    return stored + (deleted or 0)


def questions_today(db: Session, user_id: uuid.UUID) -> int:
    """Questions the user has asked since midnight UTC, including ones in conversations deleted since."""
    midnight = midnight_utc()
    stored: int = db.execute(
        select(func.count(Message.id))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(Conversation.user_id == user_id, counted_question(), Message.created_at >= midnight)
    ).scalar_one()
    deleted = db.execute(
        select(DeletedQuestions.count).where(
            DeletedQuestions.user_id == user_id, DeletedQuestions.day == midnight.date()
        )
    ).scalar_one_or_none()
    return stored + (deleted or 0)


def daily_limit(user: User, settings: Settings) -> int:
    """A personal limit set on the account wins over the default cap."""
    return user.daily_question_limit if user.daily_question_limit is not None else settings.daily_question_cap


def questions_left(db: Session, user: User, settings: Settings) -> int:
    return max(0, daily_limit(user, settings) - questions_today(db, user.id))
