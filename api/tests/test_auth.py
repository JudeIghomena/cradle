"""Sign in with Google, sessions and host scoping, end to end against the fake Google."""

import time
import uuid
from datetime import datetime
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from cradle.auth.google import AUTH_URL
from cradle.auth.sessions import SESSION_COOKIE, SIGNIN_COOKIE, issue_session
from cradle.models import AuditLog, Invite, User
from tests.conftest import make_app
from tests.conftest_env import edge_headers
from tests.google_stub import cookie_from, set_cookie_header, sign_in

ADMIN_EMAIL = "ops-ada@cradlenest.app"


def me(client, session: str | None, host: str = "app.test"):
    headers = edge_headers(host)
    if session is not None:
        headers["Cookie"] = f"{SESSION_COOKIE}={session}"
    return client.get("/api/me", headers=headers)


def audit_rows(db, action: str) -> list[AuditLog]:
    return list(db.execute(select(AuditLog).where(AuditLog.action == action)).scalars())


# Starting the flow


def test_start_sends_the_browser_to_google_with_pkce_and_a_fixed_redirect(client):
    response = client.get("/api/auth/google/start", headers=edge_headers(), follow_redirects=False)
    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith(AUTH_URL + "?")
    query = parse_qs(urlparse(location).query)
    assert query["code_challenge_method"] == ["S256"]
    assert query["scope"] == ["openid email profile"]
    assert query["redirect_uri"] == ["http://app.test/api/auth/google/callback"]
    assert len(query["state"][0]) >= 32 and len(query["nonce"][0]) >= 32
    pending = set_cookie_header(response, SIGNIN_COOKIE).lower()
    assert (
        "httponly" in pending
        and "secure" in pending
        and "samesite=lax" in pending
        and "max-age=600" in pending
    )


def test_admin_host_redirect_uri_points_at_netops(client):
    response = client.get(
        "/api/auth/google/start", headers=edge_headers("netops.test"), follow_redirects=False
    )
    query = parse_qs(urlparse(response.headers["location"]).query)
    assert query["redirect_uri"] == ["http://netops.test/api/auth/google/callback"]


# Successful sign in


def test_user_signs_in_and_gets_a_strict_host_only_session(client, google, db):
    response = sign_in(client, google)
    assert response.status_code == 302 and response.headers["location"] == "/"
    header = set_cookie_header(response, SESSION_COOKIE)
    lowered = header.lower()
    assert header.startswith("__Host-")
    assert "httponly" in lowered and "secure" in lowered and "samesite=strict" in lowered
    assert "domain=" not in lowered and "path=/" in lowered
    assert cookie_from(response, SIGNIN_COOKIE) == ""  # the one-time sign in cookie is cleared

    body = me(client, cookie_from(response, SESSION_COOKIE)).json()
    assert body["email"] == "ana.reyes@example.com" and body["kind"] == "user"
    user = db.execute(select(User).where(User.google_sub == "google-sub-ana")).scalar_one()
    assert user.last_login_at is not None


def test_returning_user_keeps_the_account_when_google_email_changes(client, google, db):
    sign_in(client, google)
    sign_in(client, google, email="ana.new@example.com")
    accounts = list(db.execute(select(User).where(User.google_sub == "google-sub-ana")).scalars())
    assert len(accounts) == 1 and accounts[0].email == "ana.new@example.com"


def test_admin_signs_in_on_netops_and_it_is_audited(client, google, db):
    response = sign_in(client, google, host="netops.test", sub="google-sub-ada", email=ADMIN_EMAIL)
    assert response.headers["location"] == "/"
    assert me(client, cookie_from(response, SESSION_COOKIE), host="netops.test").json()["kind"] == "admin"
    assert len(audit_rows(db, "admin.signin")) == 1


def test_me_reports_when_the_session_ends(client, google):
    before = time.time()
    session = cookie_from(sign_in(client, google), SESSION_COOKIE)
    body = me(client, session).json()
    ends = datetime.fromisoformat(body["session_expires_at"]).timestamp()
    assert before + 7200 - 5 <= ends <= time.time() + 7200 + 5
    assert set(body) == {"id", "name", "email", "kind", "session_expires_at"}


def test_user_and_admin_sessions_both_last_two_hours(client, google):
    user = set_cookie_header(sign_in(client, google), SESSION_COOKIE).lower()
    admin = set_cookie_header(
        sign_in(client, google, host="netops.test", sub="google-sub-ada", email=ADMIN_EMAIL), SESSION_COOKIE
    ).lower()
    assert "max-age=7200" in user and "max-age=7200" in admin


# Refusals: generic page code for the browser, the reason in the audit log


def test_personal_account_is_refused_on_netops(client, google, db):
    response = sign_in(client, google, host="netops.test")
    assert response.headers["location"] == "/?signin=refused"
    assert cookie_from(response, SESSION_COOKIE) is None
    [row] = audit_rows(db, "signin.refused")
    assert row.reason == "Personal account, not on the admin list"
    assert row.details == {"scope": "admin", "email": "ana.reyes@example.com"}
    assert db.execute(select(User)).first() is None


def test_admin_account_is_refused_on_the_user_app(client, google, db):
    response = sign_in(client, google, sub="google-sub-ada", email=ADMIN_EMAIL)
    assert response.headers["location"] == "/?signin=refused"
    assert audit_rows(db, "signin.refused")[0].reason == "Admin account, admins sign in on netops"


def test_unverified_google_email_is_refused(client, google, db):
    assert sign_in(client, google, email_verified=False).headers["location"] == "/?signin=refused"


def test_email_owned_by_another_google_account_is_refused(client, google, db):
    sign_in(client, google)
    response = sign_in(client, google, sub="google-sub-impostor")
    assert response.headers["location"] == "/?signin=refused"
    assert audit_rows(db, "signin.refused")[0].reason == "Email already belongs to another account"


def test_disabled_account_cannot_sign_in_again(client, google, db):
    sign_in(client, google)
    db.execute(select(User)).scalar_one().is_active = False
    db.flush()
    assert sign_in(client, google).headers["location"] == "/?signin=refused"


def test_invite_mode_refuses_new_accounts_without_an_invite(client, google, db, settings, monkeypatch):
    monkeypatch.setattr(settings, "signup_mode", "invite")
    assert sign_in(client, google).headers["location"] == "/?signin=refused"

    admin = User(google_sub="google-sub-ada", email=ADMIN_EMAIL, name="Ada", kind="admin")
    db.add(admin)
    db.flush()
    db.add(Invite(email="ana.reyes@example.com", invited_by=admin.id))
    db.flush()
    assert sign_in(client, google).headers["location"] == "/"


def test_invites_match_whatever_the_email_case(client, google, db, settings, monkeypatch):
    monkeypatch.setattr(settings, "signup_mode", "invite")
    admin = User(google_sub="google-sub-ada", email=ADMIN_EMAIL, name="Ada", kind="admin")
    db.add(admin)
    db.flush()
    db.add(Invite(email="Ana.Reyes@Example.com", invited_by=admin.id))
    db.flush()
    assert sign_in(client, google).headers["location"] == "/"


def test_a_non_ascii_state_is_sent_back_not_crashed(client):
    start = client.get("/api/auth/google/start", headers=edge_headers(), follow_redirects=False)
    pending = cookie_from(start, SIGNIN_COOKIE)
    response = client.get(
        "/api/auth/google/callback",
        params={"code": "c", "state": "\u00e9t\u00e9"},
        headers=edge_headers() | {"Cookie": f"{SIGNIN_COOKIE}={pending}"},
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert response.headers["location"] == "/?signin=try_again"


def test_two_first_sign_ins_at_once_send_the_loser_back(client, google, db, monkeypatch):
    # The other tab created the account between this callback's lookup and its insert.
    db.add(User(google_sub="google-sub-ana", email="ana.reyes@example.com", name="Ana", kind="user"))
    db.flush()
    monkeypatch.setattr("cradle.auth.routes._find_account", lambda _db, _identity: (None, False))
    response = sign_in(client, google)
    assert response.status_code == 302
    assert response.headers["location"] == "/?signin=try_again"


# Tampering with the flow sends the browser back with "try again"


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": "someone-elses-client.apps.googleusercontent.com"},
        {"iss": "https://accounts.evil.example"},
        {"exp": int(time.time()) - 3600, "iat": int(time.time()) - 7200},
        {"nonce": "replayed-nonce"},
    ],
    ids=["wrong-audience", "wrong-issuer", "expired", "nonce-mismatch"],
)
def test_bad_id_tokens_are_rejected(client, google, db, claims):
    response = sign_in(client, google, **claims)
    assert response.headers["location"] == "/?signin=try_again"
    assert cookie_from(response, SESSION_COOKIE) is None
    assert db.execute(select(User)).first() is None


def test_id_token_signed_by_an_unknown_key_is_rejected(client, google, monkeypatch):
    real = google.id_token
    monkeypatch.setattr(google, "id_token", lambda claims, kid=None: real(claims, kid="not-googles-key"))
    assert sign_in(client, google).headers["location"] == "/?signin=try_again"


def _started(client, host="app.test"):
    start = client.get("/api/auth/google/start", headers=edge_headers(host), follow_redirects=False)
    return parse_qs(urlparse(start.headers["location"]).query), cookie_from(start, SIGNIN_COOKIE)


def test_state_mismatch_is_rejected(client, google):
    query, pending = _started(client)
    response = client.get(
        "/api/auth/google/callback",
        params={"code": "c", "state": "forged-state"},
        headers=edge_headers() | {"Cookie": f"{SIGNIN_COOKIE}={pending}"},
        follow_redirects=False,
    )
    assert response.headers["location"] == "/?signin=try_again"
    assert google.token_calls == 0  # nothing reaches Google


def test_callback_without_the_sign_in_cookie_is_rejected(client, google):
    query, _ = _started(client)
    response = client.get(
        "/api/auth/google/callback",
        params={"code": "c", "state": query["state"][0]},
        headers=edge_headers(),
        follow_redirects=False,
    )
    assert response.headers["location"] == "/?signin=try_again"


def test_sign_in_started_on_the_user_app_cannot_finish_on_netops(client, google):
    query, pending = _started(client, host="app.test")
    response = client.get(
        "/api/auth/google/callback",
        params={"code": "c", "state": query["state"][0]},
        headers=edge_headers("netops.test") | {"Cookie": f"{SIGNIN_COOKIE}={pending}"},
        follow_redirects=False,
    )
    assert response.headers["location"] == "/?signin=try_again"


def test_wrong_pkce_verifier_is_rejected_by_google(client, google, monkeypatch):
    # The stub plays Google: a verifier that does not match the challenge gets invalid_grant.
    query, pending = _started(client)
    google.expected_challenge = "a-different-challenge"
    response = client.get(
        "/api/auth/google/callback",
        params={"code": "c", "state": query["state"][0]},
        headers=edge_headers() | {"Cookie": f"{SIGNIN_COOKIE}={pending}"},
        follow_redirects=False,
    )
    assert response.headers["location"] == "/?signin=try_again"


def test_google_error_parameter_is_handled(client):
    response = client.get(
        "/api/auth/google/callback",
        params={"error": "access_denied"},
        headers=edge_headers(),
        follow_redirects=False,
    )
    assert response.headers["location"] == "/?signin=try_again"


# Sessions


def test_api_requires_a_session(client):
    response = me(client, None)
    assert response.status_code == 401
    assert response.json()["error"] == "Sign in to continue."


def test_alg_none_session_is_rejected(client, google, db):
    sign_in(client, google)
    user = db.execute(select(User)).scalar_one()
    forged = jwt.encode(
        {
            "sub": str(user.id),
            "scope": "user",
            "typ": "session",
            "epoch": 0,
            "iat": int(time.time()),
            "exp": 9999999999,
        },
        key=None,
        algorithm="none",
    )
    assert me(client, forged).status_code == 401


def test_session_signed_with_another_secret_is_rejected(client, google, db):
    sign_in(client, google)
    user = db.execute(select(User)).scalar_one()
    forged = jwt.encode(
        {
            "sub": str(user.id),
            "scope": "user",
            "typ": "session",
            "epoch": 0,
            "iat": int(time.time()),
            "exp": 9999999999,
        },
        "x" * 64,
        algorithm="HS256",
    )
    assert me(client, forged).status_code == 401


def test_user_session_is_useless_on_netops(client, google):
    session = cookie_from(sign_in(client, google), SESSION_COOKIE)
    assert me(client, session, host="netops.test").status_code == 401


def test_admin_session_is_useless_on_the_user_app(client, google):
    session = cookie_from(
        sign_in(client, google, host="netops.test", sub="google-sub-ada", email=ADMIN_EMAIL), SESSION_COOKIE
    )
    assert me(client, session, host="app.test").status_code == 401


def test_disabling_an_account_ends_its_session(client, google, db):
    session = cookie_from(sign_in(client, google), SESSION_COOKIE)
    db.execute(select(User)).scalar_one().is_active = False
    db.flush()
    assert me(client, session).status_code == 401


def test_removing_an_admin_from_the_list_ends_their_session(client, google, settings, monkeypatch):
    session = cookie_from(
        sign_in(client, google, host="netops.test", sub="google-sub-ada", email=ADMIN_EMAIL), SESSION_COOKIE
    )
    monkeypatch.setattr(settings, "admin_emails", frozenset())
    assert me(client, session, host="netops.test").status_code == 401


def test_session_for_a_deleted_account_is_rejected(client, settings):
    token, _ = issue_session(uuid.uuid4(), "user", 0, settings)
    assert me(client, token).status_code == 401


def test_sign_out_clears_the_session(client, google):
    session = cookie_from(sign_in(client, google), SESSION_COOKIE)
    response = client.post(
        "/api/auth/signout", headers=edge_headers(origin=True) | {"Cookie": f"{SESSION_COOKIE}={session}"}
    )
    assert response.status_code == 204
    assert "max-age=0" in set_cookie_header(response, SESSION_COOKIE).lower()


def test_sign_out_works_with_an_expired_or_missing_session(client):
    response = client.post(
        "/api/auth/signout", headers=edge_headers(origin=True) | {"Cookie": f"{SESSION_COOKIE}=stale"}
    )
    assert response.status_code == 204
    assert "max-age=0" in set_cookie_header(response, SESSION_COOKIE).lower()


def signout(client, session: str | None, host: str = "app.test"):
    headers = edge_headers(host, origin=True)
    if session is not None:
        headers["Cookie"] = f"{SESSION_COOKIE}={session}"
    return client.post("/api/auth/signout", headers=headers)


def test_a_token_copied_before_sign_out_stops_working(client, google):
    session = cookie_from(sign_in(client, google), SESSION_COOKIE)
    assert me(client, session).status_code == 200
    assert signout(client, session).status_code == 204
    assert me(client, session).status_code == 401


def test_sign_out_ends_every_session_of_that_account(client, google):
    laptop = cookie_from(sign_in(client, google), SESSION_COOKIE)
    phone = cookie_from(sign_in(client, google), SESSION_COOKIE)
    assert signout(client, laptop).status_code == 204
    assert me(client, phone).status_code == 401
    fresh = cookie_from(sign_in(client, google), SESSION_COOKIE)
    assert me(client, fresh).status_code == 200


def test_an_old_token_cannot_sign_out_a_newer_session(client, google, db):
    old = cookie_from(sign_in(client, google), SESSION_COOKIE)
    signout(client, old)
    current = cookie_from(sign_in(client, google), SESSION_COOKIE)
    epoch = db.execute(select(User.session_epoch).where(User.google_sub == "google-sub-ana")).scalar_one()
    signout(client, old)
    assert (
        db.execute(select(User.session_epoch).where(User.google_sub == "google-sub-ana")).scalar_one()
        == epoch
    )
    assert me(client, current).status_code == 200


def test_sign_out_on_netops_ends_the_admin_session(client, google):
    session = cookie_from(
        sign_in(client, google, host="netops.test", sub="google-sub-ada", email=ADMIN_EMAIL), SESSION_COOKIE
    )
    assert me(client, session, host="netops.test").status_code == 200
    assert signout(client, session, host="netops.test").status_code == 204
    assert me(client, session, host="netops.test").status_code == 401


def test_a_token_without_an_epoch_is_rejected(client, google, settings):
    session = cookie_from(sign_in(client, google), SESSION_COOKIE)
    claims = jwt.decode(session, settings.jwt_secret.get_secret_value(), algorithms=["HS256"])
    del claims["epoch"]
    forged = jwt.encode(claims, settings.jwt_secret.get_secret_value(), algorithm="HS256")
    assert me(client, forged).status_code == 401


def test_sign_out_still_needs_a_same_origin_request(client):
    assert client.post("/api/auth/signout", headers=edge_headers()).status_code == 403


# Throttle


def test_sign_in_is_limited_to_ten_attempts_per_window_per_ip(db, google):
    with TestClient(make_app(db, google)) as fresh:
        headers = edge_headers() | {"X-Cradle-Client-IP": "203.0.113.7"}
        starts = [
            fresh.get("/api/auth/google/start", headers=headers, follow_redirects=False) for _ in range(11)
        ]
        assert all(r.headers["location"].startswith(AUTH_URL) for r in starts[:10])
        # A browser navigation: the eleventh gets the sign in page's own state, not a JSON 429.
        assert starts[10].status_code == 302
        assert starts[10].headers["location"] == "/?signin=try_again"
        other_ip = edge_headers() | {"X-Cradle-Client-IP": "203.0.113.8"}
        other = fresh.get("/api/auth/google/start", headers=other_ip, follow_redirects=False)
        assert other.headers["location"].startswith(AUTH_URL)


def test_callbacks_do_not_use_up_the_sign_in_budget(db, google):
    with TestClient(make_app(db, google)) as fresh:
        headers = edge_headers() | {"X-Cradle-Client-IP": "203.0.113.9"}
        for _ in range(12):
            fresh.get("/api/auth/google/callback", params={"code": "c", "state": "s"}, headers=headers)
        start = fresh.get("/api/auth/google/start", headers=headers, follow_redirects=False)
        assert start.headers["location"].startswith(AUTH_URL)
