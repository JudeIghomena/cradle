"""Append only audit log (database triggers refuse updates and deletes except from the retention job)."""

import uuid
from typing import Any

from sqlalchemy.orm import Session

from cradle.core import client_info
from cradle.models import AuditLog


def record(
    db: Session,
    action: str,
    *,
    actor_id: uuid.UUID | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    reason: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Adds the entry to the caller's transaction; it is written when the caller commits. City, browser
    and OS come from the request being served (core/client_info.py); null outside a request."""
    where = client_info.current()
    db.add(
        AuditLog(
            actor_id=actor_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            reason=reason[:500] if reason else None,
            details=details or {},
            city=where.city,
            browser=where.browser,
            os=where.os,
        )
    )
