"""Sign in with Google, sign out, and the current account.

The host decides the scope: cradlenest.app signs in users, netops.cradlenest.app signs in admins.
Redirect URIs and post sign in destinations are built from settings, never from the request, so a
forged Host header cannot send a code or a session anywhere else.
"""

import hmac
import secrets
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from cradle import audit
from cradle.auth import stepup
from cradle.auth.admins import has_active_grant
from cradle.auth.avatars import AvatarJob, avatar_url, get_avatar_job, get_avatar_store, serve_avatar
from cradle.auth.deps import current_user, sign_in_allowed
from cradle.auth.google import GoogleClient, GoogleError, GoogleIdentity, get_google, new_pkce_pair
from cradle.auth.policy import Decision, decide_sign_in
from cradle.auth.sessions import (
    SESSION_COOKIE,
    SIGNIN_COOKIE,
    clear_session_cookie,
    clear_signin_cookie,
    issue_session,
    read_session,
    read_signin_cookie,
    set_session_cookie,
    set_signin_cookie,
)
from cradle.chat.external import MeExternalCheck, me_external_check
from cradle.chat.quota import daily_limit, questions_left
from cradle.core.config import Settings, get_settings
from cradle.core.db import get_db
from cradle.core.edge import Scope, host_for_scope, public_host, public_scheme, scope_for_host
from cradle.core.logging import in_request_context, log
from cradle.documents.files import ACCEPTED_SUFFIXES
from cradle.models import Invite, User
from cradle.storage import ObjectStore

router = APIRouter()

# Routes reachable without a session. Everything else under /api must depend on current_user.
PUBLIC_ROUTES = frozenset({"/api/auth/google/start", "/api/auth/google/callback", "/api/auth/signout"})


def _scope(request: Request, settings: Settings) -> Scope:
    scope = scope_for_host(public_host(request), settings)
    assert scope is not None  # the edge guard has already refused unknown hosts
    return scope


def _redirect_uri(scope: Scope, settings: Settings) -> str:
    return f"{public_scheme(settings)}://{host_for_scope(scope, settings)}/api/auth/google/callback"


def _back_to_sign_in(code: str) -> RedirectResponse:
    # Fixed path plus a fixed code: nothing from the request is reflected. The page shows the state.
    response = RedirectResponse(f"/?signin={code}", status_code=302)
    clear_signin_cookie(response)
    return response


def _step_up_failed() -> RedirectResponse:
    response = RedirectResponse("/users?admin_error=try_again", status_code=302)
    clear_signin_cookie(response)
    return response


@router.get("/api/auth/google/start")
def google_start(
    request: Request,
    settings: Settings = Depends(get_settings),
    google: GoogleClient = Depends(get_google),
) -> RedirectResponse:
    scope = _scope(request, settings)
    if not sign_in_allowed(request):
        # A top level navigation: answer with the sign in page's own state, not a JSON error.
        log.warning("signin.throttled", scope=scope)
        return _back_to_sign_in("try_again")
    state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    verifier, challenge = new_pkce_pair()
    url = google.authorization_url(
        redirect_uri=_redirect_uri(scope, settings), state=state, nonce=nonce, code_challenge=challenge
    )
    response = RedirectResponse(url, status_code=302)
    set_signin_cookie(
        response, {"state": state, "nonce": nonce, "verifier": verifier, "scope": scope}, settings
    )
    return response


def _find_account(db: Session, identity: GoogleIdentity) -> tuple[User | None, bool]:
    """Accounts are keyed by Google subject id. Returns (account, email_taken_by_another_account)."""
    existing = db.execute(select(User).where(User.google_sub == identity.sub)).scalar_one_or_none()
    taken = (
        db.execute(
            select(User.id).where(User.email == identity.email, User.google_sub != identity.sub)
        ).first()
        is not None
    )
    return existing, taken


@router.get("/api/auth/google/callback")
def google_callback(
    request: Request,
    background: BackgroundTasks,
    code: str | None = Query(None, max_length=2048),
    state: str | None = Query(None, max_length=1024),
    error: str | None = Query(None, max_length=200),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    google: GoogleClient = Depends(get_google),
    avatars: AvatarJob = Depends(get_avatar_job),
) -> RedirectResponse:
    scope = _scope(request, settings)
    pending: dict[str, Any] | None = read_signin_cookie(request.cookies.get(SIGNIN_COOKIE), settings)
    if (
        error
        or not code
        or not state
        or pending is None
        or pending.get("scope") != scope
        or not hmac.compare_digest(state.encode(), str(pending.get("state", "")).encode())
    ):
        log.warning("signin.failed", scope=scope, reason="state", google_error=bool(error))
        if pending is not None and pending.get("purpose") == stepup.PURPOSE and scope == "admin":
            return _step_up_failed()  # cancelled at Google, or a stale tab: back to the Users page
        return _back_to_sign_in("try_again")

    # The step up return shares the owner's admin write allowance (keyed by the owner id the signed
    # cookie carries), counted before the Google code exchange or any lookup.
    throttles = request.app.state.admin_writes_throttle
    if (
        pending.get("purpose") == stepup.PURPOSE
        and scope == "admin"
        and not throttles.allow(str(pending.get("owner_id", "")))
    ):
        log.warning("admin.add_throttled")
        return _step_up_failed()

    try:
        id_token = google.exchange_code(
            code=code, redirect_uri=_redirect_uri(scope, settings), code_verifier=str(pending["verifier"])
        )
        identity = google.verify_id_token(id_token, nonce=str(pending["nonce"]))
    except GoogleError as exc:
        log.warning("signin.failed", scope=scope, reason=str(exc))
        if pending.get("purpose") == stepup.PURPOSE and scope == "admin":
            return _step_up_failed()
        return _back_to_sign_in("try_again")

    if pending.get("purpose") is not None:
        # An owner's step up for adding an admin. Decided before any account lookup, so this flow never
        # creates an account, records a sign in or issues a session.
        if pending.get("purpose") != stepup.PURPOSE or scope != "admin":
            return _back_to_sign_in("try_again")
        return stepup.finish(db, identity, pending, settings)

    existing, email_taken = _find_account(db, identity)
    if email_taken:
        decision = Decision(allowed=False, reason="Email already belongs to another account")
    else:
        invited = (
            db.execute(select(Invite.email).where(func.lower(Invite.email) == identity.email)).first()
            is not None
        )
        granted = has_active_grant(db, identity.email)
        decision = decide_sign_in(
            identity, scope, settings=settings, existing=existing, invited=invited, granted=granted
        )

    if not decision.allowed:
        audit.record(
            db,
            "signin.refused",
            target_type="google_account",
            target_id=identity.sub,
            reason=decision.reason,
            details={"scope": scope, "email": identity.email},
        )
        db.commit()
        log.info("signin.refused", scope=scope, reason=decision.reason)
        return _back_to_sign_in("refused")

    assert decision.kind is not None
    user = existing or User(
        google_sub=identity.sub, email=identity.email, name=identity.name, kind=decision.kind
    )
    user.email = identity.email  # Google emails can change; the subject id cannot.
    user.name = identity.name or user.name
    user.last_login_at = datetime.now(UTC)
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        # Two first sign ins for the same Google account at once; the other one created the account.
        db.rollback()
        log.info("signin.race", scope=scope)
        return _back_to_sign_in("try_again")
    if scope == "admin":
        audit.record(db, "admin.signin", actor_id=user.id, details={"scope": scope})
    db.commit()
    log.info("signin.ok", scope=scope, user_id=str(user.id), new_account=existing is None)
    # After the commit and after the response: a slow or refused photo never delays or fails a sign in.
    background.add_task(in_request_context(avatars.run), user.id, identity.picture)

    token, max_age = issue_session(user.id, scope, user.session_epoch, settings)
    response = RedirectResponse("/", status_code=302)
    clear_signin_cookie(response)
    set_session_cookie(response, token, max_age)
    return response


@router.post("/api/auth/signout", status_code=204)
def sign_out(
    request: Request, db: Session = Depends(get_db), settings: Settings = Depends(get_settings)
) -> Response:
    # No session needed: an expired or revoked cookie must still be clearable. The edge middleware
    # still requires a same origin Origin header, so another site cannot sign people out.
    token = request.cookies.get(SESSION_COOKIE)
    claims = read_session(token, settings) if token else None
    if claims is not None:
        # Ends this session and every other one for the account, on the server, not just this cookie.
        # Only a token that is still current can bump the epoch, so an old copy cannot.
        db.execute(
            update(User)
            .where(User.id == claims.user_id, User.session_epoch == claims.epoch)
            .values(session_epoch=User.session_epoch + 1)
        )
        db.commit()
        log.info("signout", user_id=str(claims.user_id))
    response = Response(status_code=204)
    clear_session_cookie(response)
    return response


class Me(BaseModel):
    id: str
    name: str
    email: str
    kind: str
    session_expires_at: datetime  # shown in the account card ("Signed in with Google until 15:42")
    # User accounts only (admins cannot ask questions, so both are null for them). The same count and
    # limit the chat route enforces, so the number shown matches when the cap refuses a question.
    questions_left_today: int | None = None
    daily_question_limit: int | None = None
    # User accounts only: the real upload limits, so the upload sheet never hard codes them.
    upload_max_bytes: int | None = None
    accepted_types: list[str] | None = None
    # Relative URL of the saved Google photo, or null to show initials.
    avatar_url: str | None = None
    # User accounts only: whether External check is on for this person, and today's use of its cap.
    external_check: MeExternalCheck | None = None


@router.get("/api/me")
def me(
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Me:
    left = limit = None
    if user.kind == "user":
        limit = daily_limit(user, settings)
        left = questions_left(db, user, settings)
    return Me(
        id=str(user.id),
        name=user.name,
        email=user.email,
        kind=user.kind,
        session_expires_at=request.state.session_expires_at,
        questions_left_today=left,
        daily_question_limit=limit,
        upload_max_bytes=settings.upload_max_bytes if user.kind == "user" else None,
        accepted_types=list(ACCEPTED_SUFFIXES) if user.kind == "user" else None,
        avatar_url=avatar_url(user, "/api/admin/avatars" if user.kind == "admin" else "/api/avatars"),
        external_check=me_external_check(db, user, settings) if user.kind == "user" else None,
    )


@router.get("/api/avatars/{user_id}")
def own_avatar(
    request: Request,
    user_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    store: ObjectStore | None = Depends(get_avatar_store),
) -> Response:
    """A user's own photo on the app host. Anyone else's id is 404, as a missing photo is. Admins see
    photos through /api/admin/avatars (this path is not routed on the admin host)."""
    if user.kind != "user" or user.id != user_id:
        raise HTTPException(404, "Not found")
    return serve_avatar(request, db, user, user_id, store)
