"""Netops activity log: every admin action and refused sign in, newest first, and its CSV export.

Rows come from audit_log, which database triggers keep append only (migration 0008); the daily retention
job alone removes entries older than AUDIT_RETENTION_DAYS. Each row names the target in words: the
person's name, the document's title, or the email a sign in or admin change was about.
"""

import json
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import Depends, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy import ColumnElement, String, and_, cast, func, or_, select
from sqlalchemy.orm import Session, aliased

from cradle.admin import router
from cradle.admin.common import reads_allowed
from cradle.admin.export import EXPORT_MAX, csv_response
from cradle.auth.deps import require_admin
from cradle.core.db import get_db
from cradle.models import AuditLog, Document, User

Filter = Literal["all", "signins", "people", "limits", "documents", "settings"]
# The audit actions that exist in this codebase, by filter.
FILTER_ACTIONS: dict[str, tuple[str, ...]] = {
    "signins": ("admin.signin", "signin.refused"),
    "people": ("user.suspend", "user.unsuspend", "user.external_check", "external_check.run"),
    "limits": ("user.limit",),
    "documents": (
        "document.shared_upload",
        "document.shared_delete",
        "document.reprocess",
        "document.rename",
        "document.bulk_import",
        "index.rebuild_start",
        "index.rebuild_finish",
        "index.rebuild_failed",
    ),
    "settings": (
        "admin.add",
        "admin.remove",
        "admin.add_refused",
        "settings.external_check",
        "quality.run",
    ),
}
SEARCH_INDEX = "Search index"


class Actor(BaseModel):
    name: str
    email: str


class Target(BaseModel):
    type: str
    id: str | None
    label: str | None


class ActivityRow(BaseModel):
    id: int
    at: datetime
    actor: Actor | None  # null for a refused sign in, which has no account behind it
    action: str
    target: Target | None  # null when the action has no target (a netops sign in)
    reason: str | None
    details: dict[str, Any]
    city: str | None
    browser: str | None
    os: str | None


class ActivityPage(BaseModel):
    total: int
    limit: int
    offset: int
    rows: list[ActivityRow]


ActorUser = aliased(User)
TargetUser = aliased(User)


def _query() -> Any:
    return (
        select(
            AuditLog,
            ActorUser.name.label("actor_name"),
            ActorUser.email.label("actor_email"),
            TargetUser.name.label("target_name"),
            TargetUser.email.label("target_email"),
            Document.title.label("document_title"),
        )
        .outerjoin(ActorUser, ActorUser.id == AuditLog.actor_id)
        .outerjoin(
            TargetUser,
            and_(AuditLog.target_type == "user", cast(TargetUser.id, String) == AuditLog.target_id),
        )
        .outerjoin(
            Document,
            and_(AuditLog.target_type == "document", cast(Document.id, String) == AuditLog.target_id),
        )
    )


def _where(filter: Filter, q: str) -> ColumnElement[bool]:
    parts: list[ColumnElement[bool]] = []
    if filter != "all":
        parts.append(AuditLog.action.in_(FILTER_ACTIONS[filter]))
    if q.strip():
        escaped = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        parts.append(
            or_(
                ActorUser.name.ilike(pattern, escape="\\"),
                ActorUser.email.ilike(pattern, escape="\\"),
                TargetUser.name.ilike(pattern, escape="\\"),
                TargetUser.email.ilike(pattern, escape="\\"),
                Document.title.ilike(pattern, escape="\\"),
                AuditLog.action.ilike(pattern, escape="\\"),
                AuditLog.reason.ilike(pattern, escape="\\"),
                cast(AuditLog.details, String).ilike(pattern, escape="\\"),
                AuditLog.city.ilike(pattern, escape="\\"),
            )
        )
    where: ColumnElement[bool] = and_(AuditLog.id.is_not(None), *parts)
    return where


def _label(entry: AuditLog, r: Any) -> str | None:
    details = entry.details if isinstance(entry.details, dict) else {}
    if entry.target_type == "user":
        return r.target_name or r.target_email or None
    if entry.target_type == "document":
        return r.document_title or details.get("title") or details.get("filename") or None
    if entry.target_type in ("admin_grant", "google_account"):
        return details.get("email") or None
    if entry.target_type == "index":
        return SEARCH_INDEX
    if entry.target_type == "eval_run":
        return details.get("gold") or None
    return None


def _row(r: Any) -> ActivityRow:
    entry: AuditLog = r.AuditLog
    return ActivityRow(
        id=entry.id,
        at=entry.created_at,
        actor=Actor(name=r.actor_name, email=r.actor_email) if r.actor_email is not None else None,
        action=entry.action,
        target=Target(type=entry.target_type, id=entry.target_id, label=_label(entry, r))
        if entry.target_type
        else None,
        reason=entry.reason,
        details=entry.details if isinstance(entry.details, dict) else {},
        city=entry.city,
        browser=entry.browser,
        os=entry.os,
    )


def _rows(db: Session, where: ColumnElement[bool], limit: int, offset: int) -> list[ActivityRow]:
    found = db.execute(
        _query()
        .where(where)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return [_row(r) for r in found]


@router.get("/activity")
def activity(
    request: Request,
    filter: Filter = "all",
    q: str = Query("", max_length=100),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0, le=100_000),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ActivityPage:
    reads_allowed(request, admin)
    where = _where(filter, q)
    total = db.execute(select(func.count()).select_from(_query().where(where).subquery())).scalar_one()
    return ActivityPage(total=int(total), limit=limit, offset=offset, rows=_rows(db, where, limit, offset))


@router.get("/activity/export.csv")
def export_activity(
    request: Request,
    filter: Filter = "all",
    q: str = Query("", max_length=100),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> Response:
    """The same rows as the page, newest first, at most 10,000."""
    reads_allowed(request, admin)
    rows = _rows(db, _where(filter, q), EXPORT_MAX, 0)
    return csv_response(
        "cradle-activity.csv",
        [
            "time_utc",
            "actor",
            "actor_email",
            "action",
            "target_type",
            "target_id",
            "target",
            "reason",
            "details",
            "city",
            "browser",
            "os",
        ],
        (
            [
                row.at.astimezone(UTC).isoformat(),
                row.actor.name if row.actor else "",
                row.actor.email if row.actor else "",
                row.action,
                row.target.type if row.target else "",
                (row.target.id or "") if row.target else "",
                (row.target.label or "") if row.target else "",
                row.reason or "",
                json.dumps(row.details, ensure_ascii=False, sort_keys=True),
                row.city or "",
                row.browser or "",
                row.os or "",
            ]
            for row in rows
        ),
    )
