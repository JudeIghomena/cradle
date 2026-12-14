"""POST /api/messages/{message_id}/external-check, and the External check pieces /api/me, the conversation
load and netops share (Implementation.md 4.6b, Security.md "Web content from External check").

Off unless an admin turns it on: the person's own setting when netops set one, otherwise the app wide
switch (a missing row is off). A check runs only on its owner's POST for one stored assistant message that
was answered with sources; a repeat returns the stored row without a new call. Each check is one row: it
is inserted as pending under the person's row lock before the paid call (so the daily cap holds across
replicas), then updated to done or error with its one audit entry, whatever happened during the call. Its
web text never touches the message.
"""

import time
import uuid
from datetime import UTC, datetime, timedelta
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
from cradle.chat.quota import lock_user, midnight_utc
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
PENDING_STALE = timedelta(minutes=10)
# A per replica in flight ticket expires after this, well past the model call's own 90 second timeout
# (answer/external.py CALL_TIMEOUT_S), so a running check can never lose its ticket to a second one.
EXTERNAL_CHECK_TTL_S = 180.0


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
    """Checks this person ran since midnight UTC, errors and pending ones included (each is a paid call)."""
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
    rows = [r for r in rows if not _hidden(r)]  # still running: no result yet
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


def _existing(db: Session, user_id: uuid.UUID, message_id: uuid.UUID) -> ExternalCheck | None:
    row: ExternalCheck | None = db.execute(
        select(ExternalCheck)
        .where(ExternalCheck.message_id == message_id, ExternalCheck.user_id == user_id)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    return row


def _cited_titles(citations: list[Any]) -> list[str]:
    return [str(c["document_title"]) for c in citations if isinstance(c, dict) and c.get("document_title")]


def _hidden(row: ExternalCheck) -> bool:
    """A pending check still running somewhere: counted, never shown. Past ten minutes it never finished
    (a crashed replica), and it shows as an error instead."""
    return row.status == "pending" and row.created_at > datetime.now(UTC) - PENDING_STALE


def _shown(db: Session, request: Request, row: ExternalCheck, limit: int) -> ExternalCheckOut | JSONResponse:
    """A stored check for a repeat POST: the result, or busy while it is still running."""
    used = used_today(db, row.user_id)
    db.commit()
    if _hidden(row):
        return _refuse(429, "busy", BUSY, request)
    return check_out(row, used, limit)


def _reserve(
    db: Session, request: Request, user_id: uuid.UUID, message_id: uuid.UUID, limit: int
) -> ExternalCheck | ExternalCheckOut | JSONResponse:
    """Before the paid call, in one transaction under the person's row lock: a stored check for the message
    is returned as is, the daily cap is checked, and a pending row is inserted, so it counts at once on
    every replica. Anything but a fresh pending row is the answer to send."""
    lock_user(db, user_id)
    existing = _existing(db, user_id, message_id)
    if existing is not None:
        return _shown(db, request, existing, limit)
    if used_today(db, user_id) >= limit:
        db.commit()
        return _refuse(429, "daily_limit", daily_limit_text(limit), request)
    row = ExternalCheck(user_id=user_id, message_id=message_id, status="pending", result={}, metrics={})
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()  # the same message reserved at the same moment: show that one
        stored = _existing(db, user_id, message_id)
        if stored is None:
            raise
        return _shown(db, request, stored, limit)
    return row


def _store(
    db: Session,
    user_id: uuid.UUID,
    row_id: uuid.UUID,
    message_id: uuid.UUID,
    run: CheckRun,
    metrics: dict[str, Any],
) -> ExternalCheck | None:
    """The pending row updated to done or error, with its one audit entry, in one transaction. The row is
    read again under the lock: when the conversation was deleted during the call its message_id is now
    null, and the web result is not kept (the delete already emptied it)."""
    lock_user(db, user_id)
    row = db.get(ExternalCheck, row_id, populate_existing=True)
    if row is None:  # the account itself was deleted meanwhile
        db.commit()
        return None
    row.status = run.status
    row.result = {"items": run.items} if run.status == "done" and row.message_id is not None else {}
    row.metrics = metrics
    audit.record(
        db,
        "external_check.run",
        actor_id=user_id,
        target_type="message",
        target_id=str(message_id),
        details={"message_id": str(message_id), "status": run.status, "searches": run.searches},
    )
    db.commit()
    return row


def _metrics(run: CheckRun, started: float, model: str) -> dict[str, Any]:
    usage = run.usage
    return {
        "latency_ms": int((time.monotonic() - started) * 1000),
        "searches": run.searches,
        "input_tokens": usage.input_tokens if usage else 0,
        "output_tokens": usage.output_tokens if usage else 0,
        "cost_usd": run.cost_usd,
        "model": usage.model if usage else model,
    }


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
    user_id, answer_id = user.id, message.id
    existing = _existing(db, user_id, answer_id)
    if existing is not None:  # shown again, never run or counted again
        return _shown(db, request, existing, limit)

    in_flight = request.app.state.external_check_in_flight
    key = str(user_id)
    ticket = in_flight.acquire(key)
    if ticket is None:
        return _refuse(429, "busy", BUSY, request)
    try:
        if checker is None:
            log.error("external_check.not_configured")
            db.commit()
            return _refuse(503, "not_configured", NOT_SET_UP, request)
        forbidden = forbidden_words(user.name, user.email)
        finding = findings_of(message.content, _cited_titles(citations), forbidden)
        reserved = _reserve(db, request, user_id, answer_id, limit)
        if not isinstance(reserved, ExternalCheck):
            return reserved
        row_id = reserved.id
        # Committed: the pending row counts, and no connection is held while the model and web search work.
        try:
            run: CheckRun = checker.run(finding, forbidden)
        except Exception:  # run() reports provider errors itself; anything else is still a paid attempt
            log.exception("external_check.run_failed")
            run = CheckRun(status="error", reason="exception")
        try:
            row = _store(db, user_id, row_id, answer_id, run, _metrics(run, started, checker.model))
        except Exception:
            log.exception("external_check.store_failed")
            db.rollback()
            failed = CheckRun(
                status="error", searches=run.searches, usage=run.usage, cost_usd=run.cost_usd, reason="store"
            )
            row = _store(db, user_id, row_id, answer_id, failed, _metrics(failed, started, checker.model))
        if row is None or row.message_id is None:  # deleted during the call: stored, but nothing to show
            return _refuse(404, "not_found", NOT_FOUND, request)
        log.info(
            "external_check.stored",
            user_id=str(user_id),
            message_id=str(answer_id),
            status=row.status,
            reason=run.reason,
        )
        return check_out(row, used_today(db, user_id), limit)
    finally:
        in_flight.release(key, ticket)
