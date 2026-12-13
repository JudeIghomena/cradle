"""Retention: delete conversations whose newest message is older than the retention window, and audit log
entries older than AUDIT_RETENTION_DAYS.

Runs daily inside the API as an asyncio task started at app startup. A Postgres advisory lock, held on one
connection for the whole run, means only one replica deletes at a time; the others skip that day's run.
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import CursorResult, Engine, delete, exists, select, text
from sqlalchemy.orm import Session

from cradle.chat.external import empty_results
from cradle.core.config import get_settings
from cradle.core.logging import log
from cradle.models import AuditLog, Conversation, DeletedQuestions, Message

LOCK_KEY = 7_302_514_001  # fixed advisory lock key for this job
BATCH = 1000
MAX_BATCHES = 1000  # one run deletes at most a million conversations; the next run carries on
FIRST_RUN_SECONDS = 60  # soon after startup, so frequent deploys never starve the job
INTERVAL_SECONDS = 24 * 60 * 60


def delete_expired(db: Session, now: datetime, days: int | None = None) -> int:
    """Delete, in bounded batches, every conversation with no message (and no start) inside the window."""
    cutoff = now - timedelta(days=days if days is not None else get_settings().conversation_retention_days)
    recent = exists().where(Message.conversation_id == Conversation.id, Message.created_at >= cutoff)
    total = 0
    for _ in range(MAX_BATCHES):
        batch = (
            select(Conversation.id)
            .where(Conversation.created_at < cutoff, ~recent)
            .limit(BATCH)
            .scalar_subquery()
        )
        empty_results(
            db, Conversation.id.in_(batch)
        )  # check rows outlive their message, their result does not
        result = cast(CursorResult[Any], db.execute(delete(Conversation).where(Conversation.id.in_(batch))))
        deleted = int(result.rowcount or 0)
        db.commit()
        total += deleted
        if deleted < BATCH:
            break
    # Only today's tally matters to the daily cap; older rows are dead weight.
    db.execute(delete(DeletedQuestions).where(DeletedQuestions.day < now.astimezone(UTC).date()))
    db.commit()
    return total


# The audit guard (migration 0008) refuses every UPDATE, DELETE and TRUNCATE on audit_log unless the
# transaction set this flag. Only this job sets it, with SET LOCAL, so it ends with the transaction; it is
# also switched off straight after the delete, so nothing later in the same transaction inherits it.
AUDIT_FLAG_ON = text("SET LOCAL cradle.audit_retention = 'on'")
AUDIT_FLAG_OFF = text("SET LOCAL cradle.audit_retention = 'off'")


def delete_old_audit(db: Session, now: datetime, days: int | None = None) -> int:
    """Delete, in bounded batches, audit entries older than the audit retention window."""
    cutoff = now - timedelta(days=days if days is not None else get_settings().audit_retention_days)
    total = 0
    for _ in range(MAX_BATCHES):
        batch = select(AuditLog.id).where(AuditLog.created_at < cutoff).limit(BATCH).scalar_subquery()
        db.execute(AUDIT_FLAG_ON)  # a failed delete aborts the transaction, and the rollback drops the flag
        result = cast(CursorResult[Any], db.execute(delete(AuditLog).where(AuditLog.id.in_(batch))))
        db.execute(AUDIT_FLAG_OFF)
        deleted = int(result.rowcount or 0)
        db.commit()
        total += deleted
        if deleted < BATCH:
            break
    return total


def run_once(engine: Engine, now: datetime | None = None) -> int | None:
    """One retention run under the advisory lock; None when another replica holds it."""
    with engine.connect() as conn:
        if not conn.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK_KEY}).scalar():
            conn.commit()
            log.info("retention.skipped", reason="locked")
            return None
        conn.commit()
        try:
            with Session(bind=conn) as db:
                when = now or datetime.now(UTC)
                deleted = delete_expired(db, when)
                audit_deleted = delete_old_audit(db, when)
            log.info("retention.deleted", conversations=deleted, audit_entries=audit_deleted)
            return deleted
        finally:
            conn.rollback()  # a failed batch leaves the connection usable for the unlock
            conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK_KEY})
            conn.commit()


async def retention_loop(engine: Engine) -> None:
    await asyncio.sleep(FIRST_RUN_SECONDS)
    while True:
        try:
            await asyncio.to_thread(run_once, engine)
        except Exception:
            log.exception("retention.failed")
        await asyncio.sleep(INTERVAL_SECONDS)


@contextlib.asynccontextmanager
async def retention_task(engine: Engine) -> AsyncIterator[None]:
    task = asyncio.create_task(retention_loop(engine))
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
