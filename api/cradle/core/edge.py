"""Trust boundary with the Cloudflare Worker.

The API is only reachable through the Worker. The Worker adds:
- X-Cradle-Proxy: the shared secret, proving the request came through the edge.
- X-Cradle-Host: the public host the browser used (app or admin). Trusted only after the secret checks out.
- X-Request-Id: a request id that is also returned to the browser.
- X-Cradle-Client-IP: the visitor's IP from Cloudflare, for sign in throttling.
"""

import hmac
import re
import uuid
from typing import Literal

from fastapi import Request

from cradle.core.config import Settings

Scope = Literal["user", "admin"]

PROXY_HEADER = "x-cradle-proxy"
HOST_HEADER = "x-cradle-host"
REQUEST_ID_HEADER = "x-request-id"
CLIENT_IP_HEADER = "x-cradle-client-ip"

_REQUEST_ID = re.compile(r"^[A-Za-z0-9-]{8,64}$")
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def request_id_from(request: Request) -> str:
    supplied = request.headers.get(REQUEST_ID_HEADER, "")
    return supplied if _REQUEST_ID.match(supplied) else uuid.uuid4().hex


def came_through_worker(request: Request, settings: Settings) -> bool:
    supplied = request.headers.get(PROXY_HEADER, "").encode()
    expected = settings.proxy_shared_secret.get_secret_value().encode()
    return hmac.compare_digest(supplied, expected)


def public_host(request: Request) -> str:
    return request.headers.get(HOST_HEADER, "").strip().lower()


def scope_for_host(host: str, settings: Settings) -> Scope | None:
    """The host, never the browser, decides whether this is the user app or the admin console."""
    if host == settings.app_host:
        return "user"
    if host == settings.admin_host:
        return "admin"
    return None


# The admin console reaches sign in, /api/me and the admin API only; the Worker routes the same list
# (web/worker/edge.ts). Matched against the decoded path the router sees.
_ADMIN_HOST_PATHS = (
    re.compile(r"^/api/auth/"),
    re.compile(r"^/api/me$"),
    re.compile(r"^/api/admin(?![a-z0-9_-])", re.IGNORECASE),
)


def admin_host_allows(path: str) -> bool:
    """False for every user route: on the admin host it answers as a missing route would, before any
    validation or session lookup, so an admin can never tell which user paths exist."""
    return any(pattern.match(path) for pattern in _ADMIN_HOST_PATHS)


def public_scheme(settings: Settings) -> str:
    return "http" if settings.environment in ("local", "test") else "https"


def host_for_scope(scope: Scope, settings: Settings) -> str:
    return settings.admin_host if scope == "admin" else settings.app_host


def client_ip(request: Request) -> str:
    # Trusted only because the edge guard has already checked the Worker's shared secret.
    return request.headers.get(CLIENT_IP_HEADER) or (request.client.host if request.client else "unknown")


def origin_allowed(request: Request, settings: Settings) -> bool:
    """Unsafe methods must come from a page on the same public host (defence in depth beside SameSite)."""
    if request.method not in UNSAFE_METHODS:
        return True
    origin = request.headers.get("origin")
    if origin is None:
        return False
    return origin == f"{public_scheme(settings)}://{public_host(request)}"
