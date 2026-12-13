"""Profile photos: the download guard (SSRF), saving at sign in without ever blocking it, and who may
fetch a saved photo."""

from contextlib import nullcontext

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from cradle.auth.avatars import (
    MAX_BYTES,
    AvatarJob,
    PhotoRefused,
    allowed_photo_url,
    download_photo,
    get_avatar_job,
    get_avatar_store,
)
from cradle.auth.sessions import SESSION_COOKIE
from cradle.models import User
from cradle.storage import MemoryStore
from tests.conftest import make_app
from tests.conftest_env import edge_headers
from tests.google_stub import cookie_from, sign_in
from tests.test_documents import ADMIN_EMAIL

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 200
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 200
WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 200
PICTURE = "https://lh3.googleusercontent.com/a/ACg8ocK=s96-c"


class Photos:
    """Stands in for Google's photo host; records every request so a refused URL is proven unfetched."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.response = httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"})

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.response


@pytest.fixture
def photos():
    return Photos()


@pytest.fixture
def avatar_store():
    return MemoryStore()


@pytest.fixture
def app_client(db, google, photos, avatar_store):
    app = make_app(db, google)
    app.dependency_overrides[get_avatar_store] = lambda: avatar_store
    app.dependency_overrides[get_avatar_job] = lambda: AvatarJob(
        sessions=lambda: nullcontext(db), store=avatar_store, transport=httpx.MockTransport(photos.handler)
    )
    with TestClient(app) as client:
        yield client


def headers_for(response, host: str) -> dict[str, str]:
    session = cookie_from(response, SESSION_COOKIE)
    assert session, response.headers
    return edge_headers(host) | {"Cookie": f"{SESSION_COOKIE}={session}"}


# The guard


@pytest.mark.parametrize(
    "url",
    [
        "http://lh3.googleusercontent.com/a/x",  # not https
        "https://evilgoogleusercontent.com/a/x",  # suffix without the dot
        "https://googleusercontent.com.evil.com/a/x",
        "https://googleusercontent.com/a/x",  # bare domain, no photo host
        "https://lh7.googleusercontent.com/a/x",  # only lh3 to lh6 serve profile photos
        "https://doc-0s-docs.googleusercontent.com/a/x",  # user hosted content on the same domain
        "https://x.lh3.googleusercontent.com/a/x",
        "https://lh3.googleusercontent.com:8443/a/x",  # another port
        "https://user@lh3.googleusercontent.com/a/x",  # userinfo
        "https://169.254.169.254/latest/meta-data",
        "https://localhost/a",
        "file:///etc/passwd",
        "https://lh3.googleusercontent.com:bad/a",
        "javascript:alert(1)",
    ],
)
def test_only_google_photo_hosts_over_https_are_fetched(url, photos):
    assert allowed_photo_url(url) is None
    with pytest.raises(PhotoRefused):
        download_photo(url, httpx.MockTransport(photos.handler))
    assert photos.requests == []


def test_the_photo_is_requested_at_96_px():
    assert allowed_photo_url(PICTURE) == "https://lh3.googleusercontent.com/a/ACg8ocK=s96-c"
    for n in (4, 6):
        assert allowed_photo_url(f"https://lh{n}.googleusercontent.com/a/p")
    assert allowed_photo_url("https://lh5.googleusercontent.com/a/p=s400") == (
        "https://lh5.googleusercontent.com/a/p=s96-c"
    )
    assert (
        allowed_photo_url("https://LH3.googleusercontent.com/a/p")
        == "https://lh3.googleusercontent.com/a/p=s96-c"
    )


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(302, headers={"location": "http://169.254.169.254/"}),
        httpx.Response(301, headers={"location": "https://lh3.googleusercontent.com/b"}),
        httpx.Response(404),
        httpx.Response(404, content=JPEG),  # an image body does not rescue an error status
        httpx.Response(302, content=JPEG, headers={"location": "https://lh3.googleusercontent.com/b"}),
        # No content length: the streamed byte count stops it.
        httpx.Response(200, content=iter([JPEG] + [b"\x00" * 65536] * 5)),
        httpx.Response(200, content=b"<svg onload=alert(1)>", headers={"content-type": "image/jpeg"}),
        httpx.Response(200, content=b"GIF89a" + b"\x00" * 50, headers={"content-type": "image/gif"}),
        httpx.Response(200, content=JPEG, headers={"content-length": str(MAX_BYTES + 1)}),
        httpx.Response(200, content=JPEG + b"\x00" * MAX_BYTES),  # streamed past the cap
    ],
)
def test_redirects_wrong_types_and_oversized_photos_are_refused(response, photos):
    photos.response = response
    with pytest.raises(PhotoRefused):
        download_photo(PICTURE, httpx.MockTransport(photos.handler))
    assert len(photos.requests) == 1  # never followed anywhere


@pytest.mark.parametrize(("data", "kind"), [(JPEG, "image/jpeg"), (PNG, "image/png"), (WEBP, "image/webp")])
def test_the_type_comes_from_the_bytes(data, kind, photos):
    photos.response = httpx.Response(200, content=data, headers={"content-type": "text/html"})
    assert download_photo(PICTURE, httpx.MockTransport(photos.handler)) == (data, kind)


# Saving at sign in


def test_sign_in_saves_the_photo_and_me_points_at_it(app_client, google, db, avatar_store):
    signed_in = sign_in(app_client, google, picture=PICTURE)
    me = app_client.get("/api/me", headers=headers_for(signed_in, "app.test")).json()
    user = db.execute(select(User)).scalar_one()
    assert user.avatar_key == f"avatars/{user.id}" and avatar_store.objects[user.avatar_key] == (
        JPEG,
        "image/jpeg",
    )
    assert me["avatar_url"] == f"/api/avatars/{user.id}?v={int(user.avatar_updated_at.timestamp())}"


@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(500),
        httpx.Response(200, content=b"not an image"),
        httpx.Response(302, headers={"location": "https://lh3.googleusercontent.com/x"}),
    ],
)
def test_a_failed_photo_never_blocks_sign_in(app_client, google, db, photos, failure):
    photos.response = failure
    signed_in = sign_in(app_client, google, picture=PICTURE)
    assert signed_in.headers["location"] == "/" and cookie_from(signed_in, SESSION_COOKIE)
    assert app_client.get("/api/me", headers=headers_for(signed_in, "app.test")).json()["avatar_url"] is None


def test_a_photo_host_that_errors_or_a_store_that_fails_never_blocks_sign_in(db, google, avatar_store):
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("unreachable")

    class FailingStore(MemoryStore):
        def put(self, key: str, data: bytes, content_type: str) -> None:
            raise RuntimeError("bucket down")

    for transport, store in ((httpx.MockTransport(broken), avatar_store), (None, FailingStore())):
        app = make_app(db, google)
        photos = Photos()
        app.dependency_overrides[get_avatar_job] = lambda t=transport, s=store, p=photos: AvatarJob(
            sessions=lambda: nullcontext(db), store=s, transport=t or httpx.MockTransport(p.handler)
        )
        with TestClient(app) as client:
            signed_in = sign_in(client, google, picture=PICTURE)
            assert signed_in.headers["location"] == "/" and cookie_from(signed_in, SESSION_COOKIE)


def test_a_sign_in_without_a_picture_clears_the_photo(app_client, google, db, avatar_store):
    sign_in(app_client, google, picture=PICTURE)
    user = db.execute(select(User)).scalar_one()
    assert user.avatar_key is not None
    sign_in(app_client, google)
    db.refresh(user)
    assert user.avatar_key is None and user.avatar_updated_at is None and avatar_store.objects == {}


# Who may fetch a photo


def test_a_person_fetches_their_own_photo_with_a_private_cache(app_client, google, db):
    me = headers_for(sign_in(app_client, google, picture=PICTURE), "app.test")
    user = db.execute(select(User)).scalar_one()
    photo = app_client.get(f"/api/avatars/{user.id}", headers=me)
    assert photo.status_code == 200 and photo.content == JPEG
    assert photo.headers["content-type"] == "image/jpeg"
    assert photo.headers["cache-control"] == "private, max-age=86400"
    assert photo.headers["x-content-type-options"] == "nosniff"
    again = app_client.get(f"/api/avatars/{user.id}", headers=me | {"If-None-Match": photo.headers["etag"]})
    assert again.status_code == 304 and again.content == b""


def test_another_persons_photo_is_404_and_admins_use_the_admin_path(app_client, google, db):
    ana = headers_for(sign_in(app_client, google, picture=PICTURE), "app.test")
    ana_id = db.execute(select(User.id)).scalar_one()
    ben = headers_for(sign_in(app_client, google, sub="google-sub-ben", email="ben@example.com"), "app.test")
    assert app_client.get(f"/api/avatars/{ana_id}", headers=ben).status_code == 404
    # A user cannot reach the admin path (the Worker blocks it on the app host; the API refuses too).
    assert app_client.get(f"/api/admin/avatars/{ana_id}", headers=ana).status_code == 403
    assert app_client.get(f"/api/avatars/{ana_id}", headers=edge_headers()).status_code == 401

    admin = headers_for(
        sign_in(app_client, google, host="netops.test", sub="google-sub-ada", email=ADMIN_EMAIL),
        "netops.test",
    )
    assert app_client.get(f"/api/admin/avatars/{ana_id}", headers=admin).content == JPEG
    # The user path does not exist on the admin host.
    assert app_client.get(f"/api/avatars/{ana_id}", headers=admin).status_code == 404
    rows = app_client.get("/api/admin/users", headers=admin).json()["rows"]
    with_photo = next(r for r in rows if r["email"] == "ana.reyes@example.com")
    assert with_photo["avatar_url"].startswith(f"/api/admin/avatars/{ana_id}?v=")
    without = next(r for r in rows if r["email"] == "ben@example.com")
    assert without["avatar_url"] is None and without["initials"] == "AR"  # Ben's stub name is Ana Reyes


def test_an_account_without_a_photo_is_404(app_client, google, db):
    me = headers_for(sign_in(app_client, google), "app.test")
    user_id = db.execute(select(User.id)).scalar_one()
    assert app_client.get(f"/api/avatars/{user_id}", headers=me).status_code == 404


def test_a_slow_drip_is_cut_off_by_the_total_deadline(photos, monkeypatch):
    import time

    from cradle.auth import avatars

    monkeypatch.setattr(avatars, "TIMEOUT_SECONDS", 0.2)

    def drip():
        yield JPEG
        for _ in range(20):
            time.sleep(0.05)  # each read is quick; together they pass the deadline
            yield b"\x00" * 10

    photos.response = httpx.Response(200, content=drip())
    with pytest.raises(PhotoRefused, match="too slow"):
        download_photo(PICTURE, httpx.MockTransport(photos.handler))


def test_stored_bytes_that_are_not_an_image_are_never_served(app_client, google, db, avatar_store):
    me = headers_for(sign_in(app_client, google, picture=PICTURE), "app.test")
    user = db.execute(select(User)).scalar_one()
    avatar_store.objects[user.avatar_key] = (b"<html><script>alert(1)</script>", "image/jpeg")
    assert app_client.get(f"/api/avatars/{user.id}", headers=me).status_code == 404
