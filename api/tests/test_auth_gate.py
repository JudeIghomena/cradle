"""Phase 1 security gate: each test pins one protection and fails if that protection is removed.

Written from the gate's coverage review (Crew.md section 4): every case here was either untested or
passed for the wrong reason before.
"""

import time
import uuid
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from sqlalchemy import select

from cradle.auth.sessions import SESSION_COOKIE, SIGNIN_COOKIE
from cradle.models import User
from tests.conftest import make_app
from tests.conftest_env import edge_headers
from tests.google_stub import cookie_from, default_claims, sign_in

ADMIN_EMAIL = "ops-ada@cradlenest.app"


def me(client, session: str | None, host: str = "app.test", headers: dict[str, str] | None = None):
    sent = headers if headers is not None else edge_headers(host)
    if session is not None:
        sent = sent | {"Cookie": f"{SESSION_COOKIE}={session}"}
    return client.get("/api/me", headers=sent)


def session_token(settings, user_id: uuid.UUID, *, scope: str = "user", epoch: int = 0, **overrides):
    now = int(time.time())
    claims = {
        "sub": str(user_id),
        "scope": scope,
        "typ": "session",
        "epoch": epoch,
        "iat": now,
        "exp": now + 3600,
    }
    claims.update(overrides)
    algorithm = claims.pop("alg", "HS256")
    return jwt.encode(claims, settings.jwt_secret.get_secret_value(), algorithm=algorithm)


def signed_in_user(client, google, db) -> tuple[User, str]:
    session = cookie_from(sign_in(client, google), SESSION_COOKIE)
    assert session and me(client, session).status_code == 200
    return db.execute(select(User).where(User.google_sub == "google-sub-ana")).scalar_one(), session


# The shared secret: tested on a real protected route, so the guard is the only thing that can refuse.


def test_a_real_route_without_the_proxy_secret_is_refused(client, google, db):
    _, session = signed_in_user(client, google, db)
    response = me(client, session, headers={"X-Cradle-Host": "app.test"})
    assert response.status_code == 404
    assert response.json()["error"] == "Not found"


def test_a_real_route_with_a_wrong_proxy_secret_is_refused(client, google, db):
    _, session = signed_in_user(client, google, db)
    response = me(client, session, headers=edge_headers() | {"X-Cradle-Proxy": "x" * 64})
    assert response.status_code == 404


def test_a_real_route_on_an_unknown_host_is_refused(client, google, db):
    _, session = signed_in_user(client, google, db)
    assert me(client, session, host="evil.example").status_code == 404


# Callback host: Google is set up to accept, so only the host check can stop it.


@pytest.mark.parametrize(
    ("start_host", "finish_host"), [("app.test", "netops.test"), ("netops.test", "app.test")]
)
def test_sign_in_cannot_finish_on_the_other_host(client, google, start_host, finish_host):
    start = client.get("/api/auth/google/start", headers=edge_headers(start_host), follow_redirects=False)
    query = parse_qs(urlparse(start.headers["location"]).query)
    google.expected_challenge = query["code_challenge"][0]
    google.claims = default_claims(query["nonce"][0], sub="google-sub-ada", email=ADMIN_EMAIL)
    response = client.get(
        "/api/auth/google/callback",
        params={"code": "auth-code-1", "state": query["state"][0]},
        headers=edge_headers(finish_host)
        | {"Cookie": f"{SIGNIN_COOKIE}={cookie_from(start, SIGNIN_COOKIE)}"},
        follow_redirects=False,
    )
    assert response.headers["location"] == "/?signin=try_again"
    assert google.token_calls == 0
    assert cookie_from(response, SESSION_COOKIE) is None


# Session tokens


def test_an_expired_session_is_refused(client, google, db, settings):
    user, _ = signed_in_user(client, google, db)
    past = int(time.time()) - 60
    expired = session_token(settings, user.id, epoch=user.session_epoch, iat=past - 3600, exp=past)
    assert me(client, expired).status_code == 401


@pytest.mark.parametrize("algorithm", ["HS384", "HS512"])
def test_only_hs256_sessions_are_accepted(client, google, db, settings, algorithm):
    user, _ = signed_in_user(client, google, db)
    assert (
        me(client, session_token(settings, user.id, epoch=user.session_epoch, alg=algorithm)).status_code
        == 401
    )


def test_the_scope_claim_is_checked_on_its_own(client, google, db, settings):
    # A user account holding a token that claims admin scope: only the scope check refuses it on the user app.
    user, _ = signed_in_user(client, google, db)
    assert (
        me(client, session_token(settings, user.id, scope="admin", epoch=user.session_epoch)).status_code
        == 401
    )


@pytest.mark.parametrize("value", ["stale", "a.b.c", "x" * 4000, "e30.e30.", "%00%ff"])
def test_a_malformed_session_cookie_is_a_401_not_a_500(client, value):
    assert me(client, value).status_code == 401


# Redirects: built from configured hosts only, nothing taken from the request.


def test_redirect_uri_ignores_forwarded_and_host_headers(client):
    headers = edge_headers() | {
        "X-Forwarded-Host": "evil.example",
        "Host": "evil.example",
        "Forwarded": "host=evil.example",
    }
    start = client.get("/api/auth/google/start", headers=headers, follow_redirects=False)
    query = parse_qs(urlparse(start.headers["location"]).query)
    assert query["redirect_uri"] == ["http://app.test/api/auth/google/callback"]


@pytest.mark.parametrize("param", ["next", "redirect", "return_to", "redirect_uri", "continue"])
def test_no_parameter_changes_where_sign_in_sends_the_browser(client, google, param):
    evil = {param: "https://evil.example/"}
    start = client.get("/api/auth/google/start", params=evil, headers=edge_headers(), follow_redirects=False)
    query = parse_qs(urlparse(start.headers["location"]).query)
    assert query["redirect_uri"] == ["http://app.test/api/auth/google/callback"]
    google.expected_challenge = query["code_challenge"][0]
    google.claims = default_claims(query["nonce"][0])
    done = client.get(
        "/api/auth/google/callback",
        params={"code": "auth-code-1", "state": query["state"][0], **evil},
        headers=edge_headers() | {"Cookie": f"{SIGNIN_COOKIE}={cookie_from(start, SIGNIN_COOKIE)}"},
        follow_redirects=False,
    )
    assert done.headers["location"] == "/"


# The netops refusal must not reveal whether a person already has a user account.


def test_netops_refusal_looks_the_same_for_known_and_unknown_people(client, google):
    sign_in(client, google)  # Ana now has a user account
    known = sign_in(client, google, host="netops.test")
    unknown = sign_in(client, google, host="netops.test", sub="google-sub-nobody", email="nobody@example.com")
    for response in (known, unknown):
        assert response.status_code == 302 and response.headers["location"] == "/?signin=refused"
        assert cookie_from(response, SESSION_COOKIE) is None
    names = lambda r: sorted(h.split("=", 1)[0] for h in r.headers.get_list("set-cookie"))  # noqa: E731
    assert names(known) == names(unknown)


# Throttle: 10 sign ins per 15 minute window, as Security.md states.


def test_the_sign_in_throttle_is_ten_per_fifteen_minutes(db):
    throttle = make_app(db).state.auth_throttle
    assert (throttle.limit, throttle.window) == (10, 15 * 60)


# Accepted risk (Security.md): a state stays valid with its own cookie for its 10 minutes. Replaying it
# needs the HttpOnly __Host- sign in cookie, and Google's code is single use, so the replay is refused.


def test_a_replayed_callback_cannot_sign_in_twice(client, google):
    start = client.get("/api/auth/google/start", headers=edge_headers(), follow_redirects=False)
    query = parse_qs(urlparse(start.headers["location"]).query)
    google.expected_challenge = query["code_challenge"][0]
    google.claims = default_claims(query["nonce"][0])
    callback = {
        "params": {"code": "auth-code-1", "state": query["state"][0]},
        "headers": edge_headers() | {"Cookie": f"{SIGNIN_COOKIE}={cookie_from(start, SIGNIN_COOKIE)}"},
        "follow_redirects": False,
    }
    first = client.get("/api/auth/google/callback", **callback)
    assert first.headers["location"] == "/"
    assert cookie_from(first, SIGNIN_COOKIE) == ""  # the browser drops the sign in cookie
    google.expected_challenge = "code-already-used"  # Google refuses a code the second time
    replay = client.get("/api/auth/google/callback", **callback)
    assert replay.headers["location"] == "/?signin=try_again"
    assert cookie_from(replay, SESSION_COOKIE) is None
