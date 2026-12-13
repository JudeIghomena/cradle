"""Netops admins: owners (ADMIN_EMAILS, set in Railway) and portal admins added here by an owner.

Owners add an admin after a fresh Google sign in (auth/stepup.py) and remove one with a reason. Owners
cannot be removed here. Portal admins see the list read only.
"""

import secrets
from datetime import UTC, datetime
from typing import Literal

from fastapi import Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from cradle import audit
from cradle.admin import router
from cradle.admin.common import PersonRef, initials, person_ref, reads_allowed
from cradle.auth import stepup
from cradle.auth.admins import admin_count, is_owner
from cradle.auth.avatars import url_for_viewer
from cradle.auth.deps import admin_write_allowed, require_admin, require_owner
from cradle.auth.google import GoogleClient, get_google, new_pkce_pair
from cradle.auth.sessions import set_signin_cookie
from cradle.core.config import Settings, get_settings
from cradle.core.db import get_db
from cradle.core.edge import host_for_scope, public_scheme
from cradle.core.logging import log
from cradle.models import AdminGrant, User

AVATARS = "/api/admin/avatars"


class AdminRow(BaseModel):
    email: str
    name: str  # empty until the admin first signs in
    initials: str
    avatar_url: str | None
    role: Literal["owner", "admin"]
    added_by: PersonRef | None  # null for owners (added in Railway)
    added_at: datetime | None  # null for owners
    last_seen: datetime | None
    removable: bool  # true for portal admins when the caller is an owner


class AdminsPage(BaseModel):
    admins: list[AdminRow]
    is_owner: bool  # the signed in admin
    count: int  # owners plus portal admins, the number ADMINS_MAX caps
    max: int


@router.get("/admins")
def list_admins(
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AdminsPage:
    reads_allowed(request, admin)
    caller_is_owner = is_owner(admin.email, settings)
    owners = sorted(settings.admin_emails)
    grants = list(
        db.execute(
            select(AdminGrant)
            .where(AdminGrant.removed_at.is_(None))
            .order_by(AdminGrant.created_at)
            .limit(settings.admins_max + 10)
        ).scalars()
    )
    emails = owners + [g.email for g in grants]
    accounts = {
        u.email: u
        for u in db.execute(
            select(User).where(func.lower(User.email).in_(emails or [""])).limit(len(emails) + 1)
        ).scalars()
    }
    adders = {
        u.id: u
        for u in db.execute(
            select(User).where(User.id.in_({g.added_by for g in grants} or {admin.id}))
        ).scalars()
    }

    def row(email: str, grant: AdminGrant | None) -> AdminRow:
        account = accounts.get(email)
        name = account.name if account else ""
        return AdminRow(
            email=email,
            name=name,
            initials=initials(name, email),
            avatar_url=url_for_viewer(account.id, account.avatar_key, account.avatar_updated_at, AVATARS)
            if account
            else None,
            role="admin" if grant else "owner",
            added_by=person_ref(adders.get(grant.added_by)) if grant else None,
            added_at=grant.created_at if grant else None,
            last_seen=account.last_login_at if account else None,
            removable=grant is not None and caller_is_owner,
        )

    rows = [row(email, None) for email in owners]
    rows += [row(g.email, g) for g in grants if g.email not in settings.admin_emails]
    return AdminsPage(
        admins=rows, is_owner=caller_is_owner, count=admin_count(db, settings), max=settings.admins_max
    )


class NewAdmin(BaseModel):
    email: str = Field(min_length=3, max_length=320)


class StepUp(BaseModel):
    url: str  # Google sign in for the owner; the browser navigates there


@router.post("/admins/start")
def start_add_admin(
    body: NewAdmin,
    response: Response,
    owner: User = Depends(require_owner),
    _writes: User = Depends(admin_write_allowed),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    google: GoogleClient = Depends(get_google),
) -> StepUp:
    """Checks the new admin email now, then sends the owner to Google for a fresh sign in. The grant is
    written by the callback only, after it re-checks everything."""
    email = stepup.normalise_email(body.email)
    stepup.check_new_admin(db, email, settings)
    state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    verifier, challenge = new_pkce_pair()
    redirect_uri = f"{public_scheme(settings)}://{host_for_scope('admin', settings)}/api/auth/google/callback"
    url = google.authorization_url(
        redirect_uri=redirect_uri,
        state=state,
        nonce=nonce,
        code_challenge=challenge,
        step_up_hint=owner.email,
    )
    set_signin_cookie(
        response,
        {"state": state, "nonce": nonce, "verifier": verifier, "scope": "admin"}
        | stepup.pending_cookie(owner, email),
        settings,
    )
    log.info("admin.add_started")
    return StepUp(url=url)


REMOVAL_REASON = "Removed in netops by an owner."


class Removal(BaseModel):
    """The email rides in the body, never the path: the Worker refuses any path with % (an encoded @)."""

    email: str = Field(min_length=3, max_length=254)
    reason: str = Field(default=REMOVAL_REASON, max_length=300)

    @field_validator("reason")
    @classmethod
    def _default_when_blank(cls, value: str) -> str:
        return value.strip() or REMOVAL_REASON


@router.post("/admins/remove", status_code=204)
def remove_admin(
    body: Removal,
    owner: User = Depends(require_owner),
    _writes: User = Depends(admin_write_allowed),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Response:
    """Ends the grant and every session of that admin at once; their next sign in on netops is refused."""
    email = body.email.strip().lower()
    if is_owner(email, settings):
        raise HTTPException(409, "Owners are set in Railway and cannot be removed here.")
    grant = db.execute(
        select(AdminGrant).where(AdminGrant.email == email, AdminGrant.removed_at.is_(None)).with_for_update()
    ).scalar_one_or_none()
    if grant is None:
        raise HTTPException(404, "Admin not found.")
    grant.removed_at = datetime.now(UTC)
    grant.removed_by = owner.id
    account = db.execute(select(User).where(func.lower(User.email) == email)).scalar_one_or_none()
    if account is not None:  # an admin who never signed in has no account and no session to end
        db.execute(update(User).where(User.id == account.id).values(session_epoch=User.session_epoch + 1))
    audit.record(
        db,
        "admin.remove",
        actor_id=owner.id,
        target_type="admin_grant",
        target_id=str(grant.id),
        reason=body.reason,
        details={"email": email, "user_id": str(account.id) if account else None},
    )
    db.commit()
    log.info("admin.removed", grant_id=grant.id)
    return Response(status_code=204)
