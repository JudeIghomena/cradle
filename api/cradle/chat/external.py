"""POST /api/messages/{message_id}/external-check, and the External check pieces /api/me, the conversation
load and netops share (Implementation.md 4.6b, Security.md "Web content from External check").

Off unless an admin turns it on: the person's own setting when netops set one, otherwise the app wide
switch (a missing row is off). A check runs only on its owner's POST for one stored assistant message that
was answered with sources; a repeat returns the stored row without a new call. Each check is one row, with
an audit entry; its web text never touches the message.
"""

import time
import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from cradle import audit
from cradle.answer.external import (
    CheckRun,
    ExternalChecker,
    findings_of,
    forbidden_words,
    get_external_checker,
)
from cradle.auth.deps import current_user
from cradle.chat.quota import midnight_utc
from cradle.core.config import Settings, get_settings
from cradle.core.db import get_db
from cradle.core.logging import log
from cradle.models import AppSetting, Conversation, ExternalCheck, Message, User

router = APIRouter(prefix="/api")

SETTING_KEY = "external_check"
Mode = Literal["default", "on", "off"]

NOT_FOUND = "Not found."
OFF = "External check is off."
NO_SOURCES = "Only answers with sources can be checked."
TOO_FAST = "Too many requests in a minute. Wait a moment, then try again."
BUSY = "Wait for your current check to finish, then try again."
NOT_SET_UP = "External check is not set up yet. Try again later."


def daily_limit_text(limit: int) -> str:
    return f"You have used today's {limit} external checks. They reset at midnight UTC."


# Settings


def app_enabled(db: Session) -> bool:
    row = db.get(AppSetting, SETTING_KEY)
    return bool(row is not None and isinstance(row.value, dict) and row.value.get("enabled") is True)


def mode_of(user: User) -> Mode:
    return "on" if user.external_check == "on" else "off" if user.external_check == "off" else "default"


def enabled_for(db: Session, user: User) -> bool:
    """The person's own setting when netops set one, otherwise the app wide switch."""
    if user.external_check == "on":
        return True
    if user.external_check == "off":
        return False
    return app_enabled(db)


def empty_results(db: Session, conversations: ColumnElement[bool]) -> None:
    """Before conversations are deleted: empty the stored web result of every check on their messages.
    The row, status and metrics stay (message_id then goes null), so the daily cap still counts the check;
    the claims, taken from the person's answer, go with the conversation. The caller's where clause scopes
    it (owner scoped for a person's delete)."""
    answers = (
        select(Message.id).join(Conversation, Conversation.id == Message.conversation_id).where(conversations)
    )
    db.execute(
        update(ExternalCheck)
        .where(ExternalCheck.message_id.in_(answers))
        .values(result={})
        .execution_options(synchronize_session=False)
    )


def used_today(db: Session, user_id: uuid.UUID) -> int:
    """Checks this person ran since midnight UTC, errors included (each one was a paid call)."""
    count = db.execute(
        select(func.count(ExternalCheck.id)).where(
            ExternalCheck.user_id == user_id, ExternalCheck.created_at >= midnight_utc()
        )
    ).scalar_one()
    return int(count)


# Shapes


class CheckSource(BaseModel):
    url: str
    title: str
    domain: str


class CheckItem(BaseModel):
    claim: str
    verdict: Literal["agrees", "adds", "differs"]
    note: str
    sources: list[CheckSource]


class CheckMetrics(BaseModel):
    latency_ms: int
    searches: int
    cost_usd: float


class ExternalCheckOut(BaseModel):
    id: uuid.UUID
    message_id: uuid.UUID
    status: Literal["done", "error"]
    items: list[CheckItem]
    metrics: CheckMetrics
    used: int
    limit: int
    created_at: datetime


class MeExternalCheck(BaseModel):
    enabled: bool
    used: int
    limit: int


def me_external_check(db: Session, user: User, settings: Settings) -> MeExternalCheck:
    return MeExternalCheck(
        enabled=enabled_for(db, user), used=used_today(db, user.id), limit=settings.external_check_daily_limit
    )


def check_out(row: ExternalCheck, used: int, limit: int) -> ExternalCheckOut:
    """The stored row as the API shape. Callers find rows by a live message id, so message_id is set.
    Items were validated before they were stored; they are parsed again so a row that does not fit the
    shape shows as the error state rather than failing the page."""
    metrics = row.metrics if isinstance(row.metrics, dict) else {}
    items: list[CheckItem] = []
    raw_items = row.result.get("items") if isinstance(row.result, dict) else None
    if row.status == "done" and isinstance(raw_items, list):
        try:
            items = [CheckItem.model_validate(item) for item in raw_items]
        except ValueError:
            items = []
    return ExternalCheckOut(
        id=row.id,
        message_id=row.message_id or uuid.UUID(int=0),
        status="done" if row.status == "done" and items else "error",
        items=items,
        metrics=CheckMetrics(
            latency_ms=int(metrics.get("latency_ms") or 0),
            searches=int(metrics.get("searches") or 0),
            cost_usd=float(metrics.get("cost_usd") or 0),
        ),
        used=used,
        limit=limit,
        created_at=row.created_at,
    )


def checks_for_messages(db: Session, user: User, message_ids: list[uuid.UUID]) -> dict[str, dict[str, Any]]:
    """Stored checks for the conversation load, by message id, scoped to the caller."""
    if not message_ids:
        return {}
    rows = list(
        db.execute(
            select(ExternalCheck)
            .where(ExternalCheck.user_id == user.id, ExternalCheck.message_id.in_(message_ids))
            .limit(len(message_ids))
        ).scalars()
    )
    if not rows:
        return {}
    used, limit = used_today(db, user.id), get_settings().external_check_daily_limit
    return {str(r.message_id): check_out(r, used, limit).model_dump(mode="json") for r in rows}


# The route


def _refuse(status: int, code: str, message: str, request: Request) -> JSONResponse:
    return JSONResponse(
        {"error": message, "code": code, "request_id": request.state.request_id}, status_code=status
    )


def _own_answer(db: Session, user: User, message_id: uuid.UUID) -> Message | None:
    """An assistant message in a conversation the caller owns; anything else is None (a 404)."""
    message: Message | None = db.execute(
        select(Message)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(Message.id == message_id, Message.role == "assistant", Conversation.user_id == user.id)
    ).scalar_one_or_none()
    return message


def _existing(db: Session, user: User, message_id: uuid.UUID) -> ExternalCheck | None:
    row: ExternalCheck | None = db.execute(
        select(ExternalCheck).where(ExternalCheck.message_id == message_id, ExternalCheck.user_id == user.id)
    ).scalar_one_or_none()
    return row


def _cited_titles(citations: list[Any]) -> list[str]:
    return [str(c["document_title"]) for c in citations if isinstance(c, dict) and c.get("document_title")]


@router.post("/messages/{message_id}/external-check", response_model=None)
def external_check(
    message_id: uuid.UUID,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    checker: ExternalChecker | None = Depends(get_external_checker),
) -> ExternalCheckOut | JSONResponse:
    started = time.monotonic()
    if user.kind != "user":  # admins never chat (same rule as POST /api/chat)
        return _refuse(404, "not_found", NOT_FOUND, request)
    if not request.app.state.external_check_throttle.allow(str(user.id)):
        return _refuse(429, "rate_limited", TOO_FAST, request)
    message = _own_answer(db, user, message_id)
    if message is None:
        return _refuse(404, "not_found", NOT_FOUND, request)
    if not enabled_for(db, user):
        return _refuse(403, "off", OFF, request)
    citations = message.citations if isinstance(message.citations, list) else []
    if message.outcome != "answered" or not citations:
        return _refuse(409, "no_sources", NO_SOURCES, request)
    limit = settings.external_check_daily_limit
    existing = _existing(db, user, message.id)
    if existing is not None:  # shown again, never run or counted again
        return check_out(existing, used_today(db, user.id), limit)

    in_flight = request.app.state.external_check_in_flight
    key = str(user.id)
    ticket = in_flight.acquire(key)
    if ticket is None:
        return _refuse(429, "busy", BUSY, request)
    try:
        if used_today(db, user.id) >= limit:
            db.commit()
            return _refuse(429, "daily_limit", daily_limit_text(limit), request)
        if checker is None:
            log.error("external_check.not_configured")
            return _refuse(503, "not_configured", NOT_SET_UP, request)
        forbidden = forbidden_words(user.name, user.email)
        finding = findings_of(message.content, _cited_titles(citations), forbidden)
        conversation_message = message.id
        db.commit()  # no connection is held while the model and the web search work
        run: CheckRun = checker.run(finding, forbidden)
        latency_ms = int((time.monotonic() - started) * 1000)
        usage = run.usage
        row = ExternalCheck(
            user_id=user.id,
            message_id=conversation_message,
            status=run.status,
            result={"items": run.items} if run.status == "done" else {},
            metrics={
                "latency_ms": latency_ms,
                "searches": run.searches,
                "input_tokens": usage.input_tokens if usage else 0,
                "output_tokens": usage.output_tokens if usage else 0,
                "cost_usd": run.cost_usd,
                "model": usage.model if usage else checker.model,
            },
        )
        db.add(row)
        audit.record(
            db,
            "external_check.run",
            actor_id=user.id,
            target_type="message",
            target_id=str(conversation_message),
            details={"message_id": str(conversation_message), "status": run.status, "searches": run.searches},
        )
        try:
            db.commit()
        except IntegrityError:
            db.rollback()  # the same message checked twice at once (another replica): show the stored one
            stored = _existing(db, user, conversation_message)
            if stored is None:
                raise
            return check_out(stored, used_today(db, user.id), limit)
        log.info(
            "external_check.stored",
            user_id=str(user.id),
            message_id=str(conversation_message),
            status=run.status,
            reason=run.reason,
        )
        return check_out(row, used_today(db, user.id), limit)
    finally:
        in_flight.release(key, ticket)
