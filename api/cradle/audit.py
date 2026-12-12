"""Append only audit log (the database trigger refuses updates and deletes)."""

import uuid
from typing import Any

from sqlalchemy.orm import Session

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
    """Adds the entry to the caller's transaction; it is written when the caller commits."""
    db.add(
        AuditLog(
            actor_id=actor_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            reason=reason[:500] if reason else None,
            details=details or {},
        )
    )
