"""Auth dependencies. Every protected route depends on current_user (a test enumerates routes)."""

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from cradle.auth.sessions import SESSION_COOKIE, read_session
from cradle.core.config import Settings, get_settings
from cradle.core.db import get_db
from cradle.core.edge import client_ip, public_host, scope_for_host
from cradle.models import User

SIGN_IN_AGAIN = "Sign in to continue."


def current_user(
    request: Request, db: Session = Depends(get_db), settings: Settings = Depends(get_settings)
) -> User:
    """The signed in account, valid only on the host its session was issued for."""
    scope = scope_for_host(public_host(request), settings)
    token = request.cookies.get(SESSION_COOKIE)
    claims = read_session(token, settings) if token else None
    if scope is None or claims is None or claims.scope != scope:
        raise HTTPException(401, SIGN_IN_AGAIN)
    user = db.execute(select(User).where(User.id == claims.user_id)).scalar_one_or_none()
    if user is None or not user.is_active or user.kind != scope:
        raise HTTPException(401, SIGN_IN_AGAIN)
    # Signed out since this token was issued (on this or any other device).
    if claims.epoch != user.session_epoch:
        raise HTTPException(401, SIGN_IN_AGAIN)
    # Removing an email from ADMIN_EMAILS in Railway ends that admin's access on the next request.
    if scope == "admin" and user.email not in settings.admin_emails:
        raise HTTPException(401, SIGN_IN_AGAIN)
    request.state.session_expires_at = claims.expires_at
    return user


def require_admin(request: Request, user: User = Depends(current_user)) -> User:
    """Second check for every /api/admin route, independent of the Worker's host routing."""
    if user.kind != "admin" or scope_for_host(public_host(request), get_settings()) != "admin":
        raise HTTPException(403, "Admins only.")
    return user


def sign_in_allowed(request: Request) -> bool:
    """10 sign ins per 15 minutes per client IP (global security standard, Tier 4).

    Counted on /start only: the callback is already bound to the state in the signed sign in cookie,
    so counting it too would halve the budget.
    """
    allowed: bool = request.app.state.auth_throttle.allow(client_ip(request))
    return allowed
