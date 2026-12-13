"""The daily question cap: one count, one limit, used by POST /api/chat and GET /api/me."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cradle.core.config import Settings
from cradle.models import Conversation, DeletedQuestions, Message, User


def midnight_utc() -> datetime:
    return datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


def questions_today(db: Session, user_id: uuid.UUID) -> int:
    """Questions the user has asked since midnight UTC, including ones in conversations deleted since."""
    midnight = midnight_utc()
    stored: int = db.execute(
        select(func.count(Message.id))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(Conversation.user_id == user_id, Message.role == "user", Message.created_at >= midnight)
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
