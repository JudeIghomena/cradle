"""Owner step up for adding a netops admin: a fresh Google sign in by the same owner, within 5 minutes.

POST /api/admin/admins/start checks the request and answers with a Google URL (prompt login, max_age 0).
The sign in cookie (signed, 10 minutes) carries the purpose, the pending email, the owner's id and their
session epoch. Google sends the browser back to the usual callback, which hands this purpose to finish().
The session cookie is SameSite=Strict, so the browser does not send it on that redirect: finish() trusts
only the signed cookie and the database, re-checks everything, and never issues or changes a session.
"""

import re
import time
import uuid
from typing import Any
from urllib.parse import quote

from fastapi import HTTPException
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from cradle import audit
from cradle.auth.admins import admin_count, has_active_grant, is_owner
from cradle.auth.google import GoogleIdentity
from cradle.auth.sessions import clear_signin_cookie
from cradle.core.config import Settings
from cradle.core.logging import log
from cradle.models import AdminGrant, User

PURPOSE = "add_admin"
FRESH_SECONDS = 300
CLOCK_SKEW_SECONDS = 30
# No % or ; (the Worker refuses either in any path), so an admin email is always safe to carry anywhere.
EMAIL = re.compile(r"^[a-z0-9._+'-]+@[a-z0-9-]+(\.[a-z0-9-]+)+$")
# Serialises admin additions, so two at once cannot both pass the ADMINS_MAX count.
GRANT_LOCK = 0x43_52_41_44  # "CRAD"


def normalise_email(raw: str) -> str:
    email = raw.strip().lower()
    if len(email) > 320 or not EMAIL.match(email):
        raise HTTPException(422, "Enter a valid email address.")
    return email


def check_new_admin(db: Session, email: str, settings: Settings) -> None:
    """Every rule for a new admin email, run at start and again when the grant is written."""
    if is_owner(email, settings):
        raise HTTPException(409, "That email is already an owner.")
    if has_active_grant(db, email):
        raise HTTPException(409, "That email is already an admin.")
    taken = db.execute(select(User.id).where(func.lower(User.email) == email, User.kind == "user")).first()
    if taken is not None:
        raise HTTPException(
            409, "That email belongs to a user account. Admins need a separate Google account."
        )
    if admin_count(db, settings) >= settings.admins_max:
        raise HTTPException(409, f"Netops already has {settings.admins_max} admins, the most allowed.")


def pending_cookie(owner: User, email: str) -> dict[str, Any]:
    return {
        "purpose": PURPOSE,
        "email": email,
        "owner_id": str(owner.id),
        "epoch": owner.session_epoch,
        "started_at": int(time.time()),  # signed with the cookie: the whole round trip must fit 5 minutes
    }


def _fresh(value: object, now: float) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    return now - FRESH_SECONDS <= value <= now + CLOCK_SKEW_SECONDS


def _back_to_users(flag: str) -> RedirectResponse:
    response = RedirectResponse(f"/users?{flag}", status_code=302)
    clear_signin_cookie(response)
    return response


def _refuse(db: Session, code: str, reason: str, owner_id: uuid.UUID | None, email: str) -> RedirectResponse:
    audit.record(
        db,
        "admin.add_refused",
        actor_id=owner_id,
        target_type="admin_grant",
        reason=reason,
        details={"email": email},
    )
    db.commit()
    log.info("admin.add_refused", reason=reason)
    return _back_to_users(f"admin_error={code}")


def finish(
    db: Session, identity: GoogleIdentity, pending: dict[str, Any], settings: Settings
) -> RedirectResponse:
    """Writes the grant if the fresh sign in is the same owner, recent enough, and the email still fits."""
    email = str(pending.get("email", ""))
    try:
        owner_id = uuid.UUID(str(pending.get("owner_id", "")))
    except ValueError:
        return _back_to_users("admin_error=try_again")
    owner = db.execute(select(User).where(User.id == owner_id)).scalar_one_or_none()
    if (
        owner is None
        or not owner.is_active
        or owner.kind != "admin"
        or not is_owner(owner.email, settings)
        or owner.session_epoch != pending.get("epoch")  # signed out or removed since starting
    ):
        reason = "Step up started by an account that is no longer a signed in owner"
        return _refuse(db, "refused", reason, owner.id if owner else None, email)
    same_owner = identity.sub == owner.google_sub and identity.email_verified
    if not same_owner or not is_owner(identity.email, settings):
        return _refuse(db, "mismatch", "Step up used a different Google account", owner.id, email)
    # The guarantee is a completed new Google sign in by the same owner account, within 5 minutes of
    # starting: a freshly issued ID token, a round trip that started under 5 minutes ago (from the signed
    # cookie), and auth_time too when Google sends it. A stolen Cradle session alone cannot add an admin.
    now = time.time()
    if (
        not _fresh(identity.issued_at, now)
        or not _fresh(pending.get("started_at"), now)
        or (identity.auth_time is not None and not _fresh(identity.auth_time, now))
    ):
        return _refuse(db, "stale", "Step up sign in was not fresh", owner.id, email)

    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": GRANT_LOCK})
    try:
        check_new_admin(db, normalise_email(email), settings)
    except HTTPException as exc:
        return _refuse(db, "refused", str(exc.detail), owner.id, email)
    grant = AdminGrant(email=email, added_by=owner.id)
    db.add(grant)
    db.flush()
    audit.record(
        db,
        "admin.add",
        actor_id=owner.id,
        target_type="admin_grant",
        target_id=str(grant.id),
        reason="Added in netops after a fresh Google sign in",
        details={"email": email},
    )
    db.commit()
    log.info("admin.added", grant_id=grant.id)
    return _back_to_users(f"admin_added={quote(email, safe='@')}")
