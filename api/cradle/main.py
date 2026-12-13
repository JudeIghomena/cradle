"""Cradle API entry point."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from cradle.admin import activity as _activity  # noqa: F401  (each module adds its routes to admin_router)
from cradle.admin import admins as _admins  # noqa: F401
from cradle.admin import index as _index  # noqa: F401
from cradle.admin import library as _library  # noqa: F401
from cradle.admin import overview as _overview  # noqa: F401
from cradle.admin import people as _people  # noqa: F401
from cradle.admin import quality as _quality  # noqa: F401
from cradle.admin import questions as _questions  # noqa: F401
from cradle.admin import router as admin_router
from cradle.admin import settings as _settings  # noqa: F401
from cradle.admin.index import recover_interrupted
from cradle.auth.routes import router as auth_router
from cradle.chat.external import EXTERNAL_CHECK_TTL_S
from cradle.chat.external import router as external_check_router
from cradle.chat.routes import router as chat_router
from cradle.conversations.retention import retention_task
from cradle.conversations.routes import router as conversations_router
from cradle.core import client_info
from cradle.core.config import Settings, get_settings
from cradle.core.db import get_engine
from cradle.core.edge import (
    REQUEST_ID_HEADER,
    admin_host_allows,
    came_through_worker,
    origin_allowed,
    public_host,
    request_id_from,
    scope_for_host,
)
from cradle.core.logging import configure_logging, log
from cradle.core.throttle import InFlight, SlidingWindow
from cradle.documents.routes import library_router
from cradle.documents.routes import router as documents_router  # also adds the admin document routes
from cradle.ingest.pipeline import fail_stale
from cradle.quality.run import mark_stale as mark_stale_evaluations

PUBLIC_PATHS = frozenset({"/healthz"})
# The body Starlette gives a path no route matches; a user route on the admin host answers the same.
NOT_FOUND = "Not Found"

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Cache-Control": "no-store",
}


def _error(status: int, message: str, request_id: str) -> JSONResponse:
    return JSONResponse({"error": message, "request_id": request_id}, status_code=status)


SERVER_ERROR = "Server error. Try again; if it keeps happening, quote this request id."


async def _call(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    """Run the route; an unhandled error becomes a generic 500 here, inside the middleware,
    so it still gets the security headers (Starlette's catch-all handler runs outside it)."""
    try:
        return await call_next(request)
    except Exception:
        log.exception("unhandled_error")
        return _error(500, SERVER_ERROR, request.state.request_id)


UPLOAD_PATHS = frozenset({"/api/documents", "/api/admin/documents"})
FORM_ROOM = 1024 * 1024  # multipart boundaries and headers around the file
# Every other body is a small JSON object: the largest is a bulk import of 50 set ids (about 2.5 KB) or a
# 2,000 character question. The Worker applies the same cap (web/worker/edge.ts MAX_JSON_BODY_BYTES).
JSON_MAX_BYTES = 64 * 1024
BODY_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
TOO_LARGE = "This request is too large."
NO_LENGTH = "The request did not say how large it is. Try again from the app."


def upload_size_refusal(request: Request, settings: Settings) -> tuple[int, str] | None:
    """Every body must declare its size, and it must fit, before FastAPI reads it.

    The form of an upload is parsed before any route dependency runs, sign in included, so without this an
    unauthenticated client could make the API spool a huge body to disk; a JSON body is read into memory
    whole before validation, so the same applies to it with a much smaller cap.
    """
    if request.method not in BODY_METHODS:
        return None
    declared = request.headers.get("content-length", "")
    if request.method == "POST" and request.url.path in UPLOAD_PATHS:
        if not declared.isdigit():
            return 411, "The upload did not say how large it is. Try again from the app."
        if int(declared) > settings.upload_max_bytes + FORM_ROOM:
            return 413, f"The file is larger than {settings.upload_max_bytes // (1024 * 1024)} MB."
        return None
    if "chunked" in request.headers.get("transfer-encoding", "").lower():
        return 411, NO_LENGTH
    if declared.isdigit() and int(declared) > JSON_MAX_BYTES:
        return 413, TOO_LARGE
    if declared and not declared.isdigit():
        return 411, NO_LENGTH
    return None


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Marks a search index rebuild the last process left running as failed, documents a restart left
    mid reading as failed and answer evaluations running for over 30 minutes as stopped, then starts the daily
    retention job; never in tests, which call both directly."""
    if get_settings().environment == "test":
        yield
        return
    try:
        with Session(get_engine()) as db:
            recover_interrupted(db)
    except Exception:
        log.exception("index.recover_failed")
    try:
        with Session(get_engine()) as db:
            fail_stale(db)
    except Exception:
        log.exception("ingest.recover_failed")
    try:
        with Session(get_engine()) as db:
            mark_stale_evaluations(db)
            db.commit()
    except Exception:
        log.exception("quality.recover_failed")
    async with retention_task(get_engine()):
        yield


def create_app() -> FastAPI:
    configure_logging()
    # No slash redirects: Starlette builds the Location from the API's own origin, which would tell the
    # browser where Railway serves the API (Grand Masters phase 2). A wrong slash is a plain 404.
    app = FastAPI(
        title="Cradle API",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
        lifespan=lifespan,
    )
    app.state.auth_throttle = SlidingWindow(get_settings().auth_attempts_per_window, 15 * 60)
    app.state.chat_throttle = SlidingWindow(get_settings().chat_per_minute, 60)
    app.state.chat_in_flight = InFlight(get_settings().chat_concurrent)
    app.state.search_throttle = SlidingWindow(get_settings().search_per_minute, 60)
    app.state.upload_throttle = SlidingWindow(get_settings().uploads_per_hour, 60 * 60)
    app.state.library_add_throttle = SlidingWindow(get_settings().library_adds_per_hour, 60 * 60)
    app.state.documents_list_throttle = SlidingWindow(get_settings().documents_list_per_minute, 60)
    app.state.reads_throttle = SlidingWindow(get_settings().reads_per_minute, 60)
    app.state.admin_writes_throttle = SlidingWindow(get_settings().admin_writes_per_minute, 60)
    app.state.avatars_throttle = SlidingWindow(get_settings().avatars_per_minute, 60)
    app.state.bulk_import_throttle = SlidingWindow(1, 10 * 60)  # one bulk DailyMed import per admin
    # External check: the chat per minute allowance (its own counter) and one check at a time per person.
    app.state.external_check_throttle = SlidingWindow(get_settings().chat_per_minute, 60)
    app.state.external_check_in_flight = InFlight(1, ttl_seconds=EXTERNAL_CHECK_TTL_S)
    app.include_router(auth_router)
    app.include_router(documents_router)
    app.include_router(library_router)
    app.include_router(chat_router)
    app.include_router(external_check_router)
    app.include_router(conversations_router)
    app.include_router(admin_router)

    @app.middleware("http")
    async def edge_guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        settings = get_settings()
        request_id = request_id_from(request)
        request.state.request_id = request_id
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id, path=request.url.path)
        client_info.set_current(client_info.NOWHERE)

        if request.url.path not in PUBLIC_PATHS:
            # Requests that skip the Worker are refused without saying why.
            trusted = came_through_worker(request, settings)
            if trusted:  # the Worker's city header means something only once the secret checks out
                client_info.set_current(client_info.from_request(request))
            if not trusted:
                log.warning("edge.refused", reason="proxy_secret")
                response: Response = _error(404, "Not found", request_id)
            elif (scope := scope_for_host(public_host(request), settings)) is None:
                log.warning("edge.refused", reason="unknown_host")
                response = _error(404, "Not found", request_id)
            elif not origin_allowed(request, settings):
                log.warning("edge.refused", reason="origin")
                response = _error(403, "This request was blocked. Reload the page and try again.", request_id)
            elif scope == "admin" and not admin_host_allows(request.url.path):
                # User routes do not exist on the admin host: the same 404 as a missing route, before
                # FastAPI validates anything, so an admin gets 404 and never 422 (Grand Masters phase 3).
                response = _error(404, NOT_FOUND, request_id)
            elif (refused := upload_size_refusal(request, settings)) is not None:
                response = _error(*refused, request_id)
            else:
                response = await _call(request, call_next)
        else:
            response = await _call(request, call_next)

        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        response.headers[REQUEST_ID_HEADER] = request_id
        # The route, its streamed body and its background tasks run with their own copy of the context
        # (bound above), so clearing here ends the request's log context without touching theirs.
        structlog.contextvars.clear_contextvars()
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        message = exc.detail if isinstance(exc.detail, str) and exc.status_code < 500 else "Server error"
        return _error(exc.status_code, message, request.state.request_id)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return _error(422, "Some fields are missing or not valid.", request.state.request_id)

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> JSONResponse:
        try:
            with get_engine().connect() as conn:
                conn.execute(text("SELECT 1"))
        except Exception:
            log.exception("healthz.database_unreachable")
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return JSONResponse({"status": "ok"})

    return app


app = create_app()
