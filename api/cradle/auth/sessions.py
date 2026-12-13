"""Session JWTs and the short lived sign in cookie.

Session: HS256 JWT in an httpOnly, Secure, SameSite=Strict, host only cookie. 2 hours for users and
admins. Each token carries the account's session epoch; sign out bumps it, so a token issued before
sign out stops working on the server too, not just in the browser. The algorithm is pinned on every
decode, so alg none and algorithm confusion fail.

Sign in cookie: state, nonce and PKCE verifier, signed with itsdangerous, 10 minutes, SameSite=Lax so it
survives the redirect back from Google.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from itsdangerous import BadSignature, URLSafeTimedSerializer
from starlette.responses import Response

from cradle.core.config import Settings
from cradle.core.edge import Scope

# The __Host- prefix makes the browser refuse the cookie unless it is Secure, path /, with no Domain.
SESSION_COOKIE = "__Host-cradle_session"
SIGNIN_COOKIE = "__Host-cradle_signin"
ALGORITHM = "HS256"
SIGNIN_MAX_AGE = 600


@dataclass(frozen=True)
class SessionClaims:
    user_id: uuid.UUID
    scope: Scope
    epoch: int
    expires_at: datetime


def issue_session(user_id: uuid.UUID, scope: Scope, epoch: int, settings: Settings) -> tuple[str, int]:
    hours = settings.admin_session_hours if scope == "admin" else settings.user_session_hours
    now = datetime.now(UTC)
    claims = {
        "sub": str(user_id),
        "scope": scope,
        "typ": "session",
        "epoch": epoch,
        "iat": now,
        "exp": now + timedelta(hours=hours),
    }
    return jwt.encode(claims, settings.jwt_secret.get_secret_value(), algorithm=ALGORITHM), hours * 3600


def read_session(token: str, settings: Settings) -> SessionClaims | None:
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[ALGORITHM],
            options={"require": ["sub", "scope", "typ", "epoch", "iat", "exp"]},
        )
        user_id = uuid.UUID(claims["sub"])
    except (jwt.PyJWTError, ValueError):
        return None
    epoch = claims["epoch"]
    if claims["typ"] != "session" or claims["scope"] not in ("user", "admin"):
        return None
    if not isinstance(epoch, int) or isinstance(epoch, bool):
        return None
    expires_at = datetime.fromtimestamp(claims["exp"], UTC)
    return SessionClaims(user_id=user_id, scope=claims["scope"], epoch=epoch, expires_at=expires_at)


def set_session_cookie(response: Response, token: str, max_age: int) -> None:
    response.set_cookie(
        SESSION_COOKIE, token, max_age=max_age, path="/", secure=True, httponly=True, samesite="strict"
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="strict")


def _signin_serializer(settings: Settings) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(settings.jwt_secret.get_secret_value(), salt="cradle.signin")


def set_signin_cookie(response: Response, data: dict[str, Any], settings: Settings) -> None:
    value = _signin_serializer(settings).dumps(data)
    response.set_cookie(
        SIGNIN_COOKIE, value, max_age=SIGNIN_MAX_AGE, path="/", secure=True, httponly=True, samesite="lax"
    )


def read_signin_cookie(value: str | None, settings: Settings) -> dict[str, Any] | None:
    if not value:
        return None
    try:
        data = _signin_serializer(settings).loads(value, max_age=SIGNIN_MAX_AGE)
    except BadSignature:  # also covers SignatureExpired
        return None
    return data if isinstance(data, dict) else None


def clear_signin_cookie(response: Response) -> None:
    response.delete_cookie(SIGNIN_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
