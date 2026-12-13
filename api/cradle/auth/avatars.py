"""Profile photos: a copy of the Google picture, saved at each sign in and served from our own domain.

The picture URL comes from the verified ID token, but it is still a URL chosen outside the app, so the
download is guarded (Security.md, SSRF): https only, a googleusercontent.com host, no redirects followed,
5 seconds in total, at most 256 KB read, and the type taken from the bytes, never from the response.
Nothing here can block or fail a sign in: the job runs after the sign in response and only logs.
"""

import re
import time
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlsplit, urlunsplit

import httpx
from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from cradle.core.db import session_factory
from cradle.core.logging import log
from cradle.models import User
from cradle.storage import ObjectStore, optional_store

MAX_BYTES = 256 * 1024
TIMEOUT_SECONDS = 5.0
PHOTO_HOSTS = frozenset(f"lh{n}.googleusercontent.com" for n in (3, 4, 5, 6))
SIZE_SUFFIX = re.compile(r"=s\d+(-c)?$")


class PhotoRefused(Exception):
    """The photo was not saved. The reason goes to the server log only."""


def allowed_photo_url(url: str) -> str | None:
    """The URL to request (asking Google for 96 px), or None when it is not a Google photo URL."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or port not in (None, 443) or parts.username or parts.password:
        return None
    # Exact names only: Google serves profile photos from lh3 to lh6; any other googleusercontent.com
    # name (including user hosted content) is refused.
    if host not in PHOTO_HOSTS:
        return None
    if parts.netloc.lower() != host:  # no port, userinfo or other decoration in the authority
        return None
    path = parts.path or "/"
    path = SIZE_SUFFIX.sub("=s96-c", path) if SIZE_SUFFIX.search(path) else path + "=s96-c"
    return urlunsplit(("https", host, path, parts.query, ""))


def sniff_image(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def download_photo(url: str, transport: httpx.BaseTransport | None = None) -> tuple[bytes, str]:
    """The photo bytes and their sniffed type. Raises PhotoRefused for anything outside the guard."""
    target = allowed_photo_url(url)
    if target is None:
        raise PhotoRefused("photo host not allowed")
    deadline = time.monotonic() + TIMEOUT_SECONDS
    with (
        httpx.Client(transport=transport, timeout=TIMEOUT_SECONDS, follow_redirects=False) as http,
        http.stream("GET", target, headers={"Accept": "image/webp,image/png,image/jpeg"}) as response,
    ):
        if response.status_code != 200:  # a redirect is a refusal, never followed
            raise PhotoRefused(f"photo request returned {response.status_code}")
        declared = response.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_BYTES:
            raise PhotoRefused("photo too large")
        data = bytearray()
        for chunk in response.iter_bytes():
            data.extend(chunk)
            if len(data) > MAX_BYTES:
                raise PhotoRefused("photo too large")
            if time.monotonic() > deadline:  # httpx timeouts are per read; this one is for the whole body
                raise PhotoRefused("photo download too slow")
    kind = sniff_image(bytes(data))
    if kind is None:
        raise PhotoRefused("photo is not a JPEG, PNG or WebP image")
    return bytes(data), kind


def avatar_key(user_id: uuid.UUID) -> str:
    return f"avatars/{user_id}"


Prefix = str  # "/api/avatars" on the app host, "/api/admin/avatars" on netops


def avatar_url(user: User, prefix: Prefix) -> str | None:
    """Relative, versioned by the save time so a new photo is never served from a stale cache."""
    return url_for_viewer(user.id, user.avatar_key, user.avatar_updated_at, prefix)


def url_for_viewer(
    user_id: uuid.UUID, key: str | None, updated: datetime | None, prefix: Prefix
) -> str | None:
    """avatar_url for list queries that select columns, not User rows."""
    if not key or updated is None:
        return None
    return f"{prefix}/{user_id}?v={int(updated.timestamp())}"


@dataclass
class AvatarJob:
    sessions: Callable[[], AbstractContextManager[Session]]
    store: ObjectStore | None
    transport: httpx.BaseTransport | None = None

    def run(self, user_id: uuid.UUID, picture: str | None) -> None:
        try:
            self._run(user_id, picture)
        except Exception:  # never surfaces: the person is already signed in
            log.exception("avatar.failed", user_id=str(user_id))

    def _run(self, user_id: uuid.UUID, picture: str | None) -> None:
        if self.store is None:
            log.info("avatar.skipped", reason="no_store")
            return
        key = avatar_key(user_id)
        if picture is None:
            with self.sessions() as db:
                user = db.execute(select(User).where(User.id == user_id)).scalar_one_or_none()
                if user is None or user.avatar_key is None:
                    return
                user.avatar_key = None
                user.avatar_updated_at = None
                db.commit()
            self.store.delete(key)
            log.info("avatar.cleared", user_id=str(user_id))
            return
        try:
            data, kind = download_photo(picture, self.transport)
        except (PhotoRefused, httpx.HTTPError) as exc:
            log.warning("avatar.refused", user_id=str(user_id), reason=str(exc)[:200])
            return
        self.store.put(key, data, kind)
        with self.sessions() as db:
            user = db.execute(select(User).where(User.id == user_id)).scalar_one_or_none()
            if user is None:
                return
            user.avatar_key = key
            user.avatar_updated_at = datetime.now(UTC)
            db.commit()
        log.info("avatar.saved", user_id=str(user_id), size=len(data))


NOT_FOUND = "Not found"


def get_avatar_store() -> ObjectStore | None:
    return optional_store()


def serve_avatar(
    request: Request, db: Session, viewer: User, user_id: uuid.UUID, store: ObjectStore | None
) -> Response:
    """The saved photo with a private cache and an ETag. The caller has already decided the viewer may
    see this account's photo; anything missing is the same 404."""
    if not request.app.state.avatars_throttle.allow(str(viewer.id)):
        raise HTTPException(429, "Too many requests. Wait a minute and try again.")
    row = db.execute(select(User.avatar_key, User.avatar_updated_at).where(User.id == user_id)).first()
    if row is None or not row.avatar_key or row.avatar_updated_at is None:
        raise HTTPException(404, NOT_FOUND)
    etag = f'"{user_id.hex[:12]}-{int(row.avatar_updated_at.timestamp())}"'
    headers = {"ETag": etag, "Cache-Control": "private, max-age=86400"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    if store is None:
        raise HTTPException(404, NOT_FOUND)
    try:
        data = store.get(row.avatar_key)
    except Exception as exc:
        log.warning("avatar.read_failed", user_id=str(user_id))
        raise HTTPException(404, NOT_FOUND) from exc
    kind = sniff_image(data)
    if kind is None:  # never serve stored bytes as anything but the image type they are
        raise HTTPException(404, NOT_FOUND)
    return Response(content=data, media_type=kind, headers=headers)


def get_avatar_job(store: ObjectStore | None = Depends(get_avatar_store)) -> AvatarJob:
    """No bucket configured (local runs): the job skips photos and initials show."""
    return AvatarJob(sessions=session_factory(), store=store)
