"""Netops PR 9: users, person page, limits, suspensions, admin management with owner step up, overview
and recent questions. Real app and Postgres; the fake Google from google_stub."""

import time
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, unquote, urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from cradle.admin.common import CHICAGO, chicago_midnight, chicago_today
from cradle.auth.sessions import SESSION_COOKIE, SIGNIN_COOKIE
from cradle.core.throttle import SlidingWindow
from cradle.models import AdminGrant, AuditLog, Conversation, Document, Message, User
from tests.conftest import make_app
from tests.conftest_env import edge_headers
from tests.google_stub import cookie_from, default_claims, sign_in
from tests.test_documents import ADMIN_EMAIL, account

OWNER_SUB = "google-sub-ada"
NEW_ADMIN = "ops-tunde@cradlenest.app"


def audit_rows(db, action: str) -> list[AuditLog]:
    return list(db.execute(select(AuditLog).where(AuditLog.action == action)).scalars())


def owner_session(client, google) -> dict[str, str]:
    session = cookie_from(
        sign_in(client, google, host="netops.test", sub=OWNER_SUB, email=ADMIN_EMAIL, name="Ada Obi"),
        SESSION_COOKIE,
    )
    assert session
    return edge_headers("netops.test", origin=True) | {"Cookie": f"{SESSION_COOKIE}={session}"}


def session_headers(response, host: str) -> dict[str, str]:
    session = cookie_from(response, SESSION_COOKIE)
    assert session, response.headers
    return edge_headers(host, origin=True) | {"Cookie": f"{SESSION_COOKIE}={session}"}


def start_step_up(client, headers, email: str = NEW_ADMIN):
    return client.post("/api/admin/admins/start", json={"email": email}, headers=headers)


def finish_step_up(client, google, start, **claims):
    """Google's redirect back after the owner's fresh sign in. The browser sends only the Lax sign in
    cookie here: the Strict session cookie does not travel on a cross site redirect."""
    assert start.status_code == 200, start.text
    query = parse_qs(urlparse(start.json()["url"]).query)
    google.expected_challenge = query["code_challenge"][0]
    google.claims = default_claims(
        query["nonce"][0],
        **({"sub": OWNER_SUB, "email": ADMIN_EMAIL} | claims),
    )
    pending = cookie_from(start, SIGNIN_COOKIE)
    return client.get(
        "/api/auth/google/callback",
        params={"code": "auth-code-1", "state": query["state"][0]},
        headers=edge_headers("netops.test") | {"Cookie": f"{SIGNIN_COOKIE}={pending}"},
        follow_redirects=False,
    )


def add_admin(client, google, owner, email: str = NEW_ADMIN):
    done = finish_step_up(client, google, start_step_up(client, owner, email))
    assert done.headers["location"] == f"/users?admin_added={email}", done.headers["location"]
    return done


def portal_admin_session(client, google, db, email: str = NEW_ADMIN, sub: str = "google-sub-tunde"):
    owner = owner_session(client, google)
    add_admin(client, google, owner, email)
    return session_headers(
        sign_in(client, google, host="netops.test", sub=sub, email=email, name="Tunde Bello"), "netops.test"
    )


# Who can reach the admin routes

READ_ROUTES = [
    "/api/admin/overview",
    "/api/admin/questions/recent",
    "/api/admin/users",
    "/api/admin/admins",
]


@pytest.mark.parametrize("path", READ_ROUTES)
def test_admin_reads_refuse_user_accounts_and_signed_out_requests(client, db, settings, path):
    _, user_headers = account(db, settings)
    # The Worker answers 404 for /api/admin on the app host; the API's own check refuses with 403.
    assert client.get(path, headers=user_headers).status_code == 403
    assert client.get(path, headers=edge_headers("netops.test")).status_code == 401


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/admin/users/{id}"),
        ("PATCH", "/api/admin/users/{id}/limit"),
        ("POST", "/api/admin/users/{id}/suspend"),
        ("POST", "/api/admin/users/{id}/unsuspend"),
        ("GET", "/api/admin/avatars/{id}"),
        ("POST", "/api/admin/admins/start"),
        ("POST", "/api/admin/admins/remove"),
    ],
)
def test_every_admin_route_refuses_a_user_account(client, db, settings, method, path):
    target, user_headers = account(db, settings)
    body = {"reason": "x", "limit": 5, "email": "ops-ife@cradlenest.app"}
    url = path.format(id=target.id)
    assert client.request(method, url, json=body, headers=user_headers).status_code == 403
    signed_out = edge_headers("netops.test", origin=True)
    assert client.request(method, url, json=body, headers=signed_out).status_code == 401


def test_writes_target_user_accounts_only(client, google, db):
    owner = owner_session(client, google)
    admin_account = db.execute(select(User).where(User.email == ADMIN_EMAIL)).scalar_one()
    for action in ("suspend", "unsuspend"):
        url = f"/api/admin/users/{admin_account.id}/{action}"
        assert client.post(url, json={"reason": "x"}, headers=owner).status_code == 404
    db.refresh(admin_account)
    assert admin_account.is_active


def test_a_cancelled_step_up_returns_to_the_users_page(client, google, db):
    owner = owner_session(client, google)
    start = start_step_up(client, owner)
    query = parse_qs(urlparse(start.json()["url"]).query)
    assert "claims" not in query
    pending = {"Cookie": f"{SIGNIN_COOKIE}={cookie_from(start, SIGNIN_COOKIE)}"}
    for params in ({"error": "access_denied", "state": query["state"][0]}, {"code": "c", "state": "wrong"}):
        back = client.get(
            "/api/auth/google/callback",
            params=params,
            headers=edge_headers("netops.test") | pending,
            follow_redirects=False,
        )
        assert back.headers["location"] == "/users?admin_error=try_again"
    assert db.execute(select(AdminGrant)).first() is None


def test_admin_writes_refuse_user_accounts(client, db, settings):
    target, user_headers = account(db, settings)
    body = {"reason": "test", "limit": 5}
    assert (
        client.patch(f"/api/admin/users/{target.id}/limit", json=body, headers=user_headers).status_code
        == 403
    )
    assert (
        client.post(f"/api/admin/users/{target.id}/suspend", json=body, headers=user_headers).status_code
        == 403
    )
    assert start_step_up(client, user_headers).status_code == 403
    db.refresh(target)
    assert target.daily_question_limit is None and target.is_active


# Users list


def ask(db, user: User, *, outcome: str = "answered", when: datetime | None = None, **metrics) -> Message:
    """One stored question and its reply, as the chat route writes them."""
    when = when or datetime.now(UTC)
    conversation = Conversation(user_id=user.id, title="t")
    db.add(conversation)
    db.flush()
    request_id = uuid.uuid4().hex
    db.add(
        Message(
            conversation_id=conversation.id,
            role="user",
            content=metrics.pop("question", "What is the dose?"),
            request_id=request_id,
            created_at=when,
        )
    )
    reply = Message(
        conversation_id=conversation.id,
        role="assistant",
        content="answer",
        outcome=outcome,
        citations=metrics.pop("citations", []),
        metrics={"latency_ms": 1000, "cost_usd": 0.01} | metrics,
        request_id=request_id,
        created_at=when + timedelta(seconds=1),
    )
    db.add(reply)
    db.flush()
    return reply


def test_users_list_counts_filters_and_searches(client, google, db, settings):
    owner = owner_session(client, google)
    busy, _ = account(db, settings, email="sam.patel@example.com")
    busy.name = "Sam Patel"
    busy.daily_question_limit = 2
    quiet, _ = account(db, settings, email="ada.obi@example.com")
    quiet.name = "Ada Obi"
    gone, _ = account(db, settings, email="jordan_lee@example.com")
    gone.is_active = False
    for _ in range(2):
        ask(db, busy)
    ask(db, quiet)

    page = client.get("/api/admin/users", headers=owner).json()
    assert page["counts"] == {"all": 3, "active": 1, "at_limit": 1, "suspended": 1}
    rows = {r["email"]: r for r in page["rows"]}
    assert rows["sam.patel@example.com"] | {"id": None, "joined": None, "last_seen": None} == {
        "id": None,
        "name": "Sam Patel",
        "email": "sam.patel@example.com",
        "initials": "SP",
        "avatar_url": None,
        "status": "at_limit",
        "today_used": 2,
        "today_limit": 2,
        "questions_7d": 2,
        "joined": None,
        "last_seen": None,
    }
    assert rows["ada.obi@example.com"]["today_limit"] == settings.daily_question_cap
    assert page["signup_mode"] == "open"
    assert ADMIN_EMAIL not in rows  # admin accounts are not users

    at_limit = client.get("/api/admin/users?filter=at_limit", headers=owner).json()
    assert [r["email"] for r in at_limit["rows"]] == ["sam.patel@example.com"] and at_limit["total"] == 1
    found = client.get("/api/admin/users?q=OBI", headers=owner).json()
    assert [r["email"] for r in found["rows"]] == ["ada.obi@example.com"]
    # LIKE wildcards are matched literally.
    assert client.get("/api/admin/users?q=%25", headers=owner).json()["total"] == 0
    assert [r["email"] for r in client.get("/api/admin/users?q=_", headers=owner).json()["rows"]] == [
        "jordan_lee@example.com"
    ]
    paged = client.get("/api/admin/users?limit=1&offset=1", headers=owner).json()
    assert len(paged["rows"]) == 1 and paged["total"] == 3
    assert client.get("/api/admin/users?filter=everyone", headers=owner).status_code == 422
    assert client.get("/api/admin/users?limit=1000", headers=owner).status_code == 422


# Person page


def test_person_page_reports_their_numbers(client, google, db, settings):
    owner = owner_session(client, google)
    sam, _ = account(db, settings)
    doc = Document(
        owner_id=sam.id,
        title="Renal table",
        filename="renal.pdf",
        r2_key=f"documents/{uuid.uuid4().hex}",
        mime_type="application/pdf",
        size_bytes=10,
        page_count=4,
        status="ready",
    )
    reading = Document(
        owner_id=sam.id,
        title="Protocol",
        filename="p.pdf",
        r2_key=f"documents/{uuid.uuid4().hex}",
        mime_type="application/pdf",
        size_bytes=10,
        status="processing",
    )
    db.add_all([doc, reading])
    db.flush()
    ask(db, sam, citations=[{"document_id": str(doc.id), "page": 1}], cost_usd=0.02)
    ask(db, sam, outcome="refused", cost_usd=0.0)
    ask(db, sam, outcome="flagged", moderation="safety", question="private words")
    ask(db, sam, outcome="flagged", moderation="declined", question="declined words", cost_usd=0.5)
    client.patch(
        f"/api/admin/users/{sam.id}/limit", json={"limit": 80, "reason": "Review week"}, headers=owner
    )

    page = client.get(f"/api/admin/users/{sam.id}", headers=owner).json()
    assert page["user"]["status"] == "active" and page["user"]["today_limit"] == 80
    assert page["limit"]["value"] == 80 and page["limit"]["custom"] is True
    assert page["limit"]["set_by"]["email"] == ADMIN_EMAIL and page["limit"]["set_at"]
    # Safety and declined turns are left out of the person page entirely.
    assert (page["questions_14d"]["value"], page["questions_14d"]["compare"]) == (2, 0)
    assert page["cited_share"]["value"] == 0.5
    assert page["documents"] == {"added": 2, "reading": 1}
    assert page["questions_14d"]["spark"] == [0.0] * 13 + [2.0]
    assert page["cited_share"]["spark"] == [None] * 13 + [0.5]
    assert page["week"] == {"questions": 2, "cited_share": 0.5, "documents": 2, "spend_usd": 0.02}
    assert page["spend_14d"]["total_usd"] == pytest.approx(0.02)  # flagged rows excluded
    assert page["outcomes"] == {"answered": 1, "not_in_documents": 1, "failed": 0}
    assert len(page["per_day"]) == 14
    assert page["per_day"][-1] == {"date": str(chicago_today()), "questions": 2}
    cited = {d["title"]: d["times_cited"] for d in page["document_list"]}
    assert cited == {"Renal table": 1, "Protocol": 0}
    assert len(page["recent_questions"]) == 2
    assert "private words" not in str(page) and "declined words" not in str(page)
    answered = next(r for r in page["recent_questions"] if r["outcome"] == "answered")
    assert answered["question"] == "What is the dose?" and answered["sources"] == 1
    assert [a["action"] for a in page["admin_actions"]] == ["user.limit"]
    assert page["admin_actions"][0]["reason"] == "Review week"


def test_flagged_turns_leave_no_trace_on_a_named_person(client, google, db, settings):
    """Safety and declined turns count nowhere a person is named: users rows, last seen, the person page
    and the app average it is compared with all share one definition (answered, refused or error)."""
    owner = owner_session(client, google)
    hidden, _ = account(db, settings, email="hidden@example.com")
    signed_in = datetime.now(UTC) - timedelta(days=3)
    hidden.last_login_at = signed_in
    now = datetime.now(UTC)
    ask(db, hidden, outcome="flagged", moderation="safety", when=now - timedelta(hours=1), cost_usd=0.3)
    ask(db, hidden, outcome="flagged", moderation="declined", when=now - timedelta(hours=2), cost_usd=0.3)
    sam, _ = account(db, settings, email="sam@example.com")
    ask(db, sam, citations=[{"document_id": "x"}])
    ask(db, sam, outcome="refused")
    ask(db, sam, outcome="error")

    rows = {r["email"]: r for r in client.get("/api/admin/users", headers=owner).json()["rows"]}
    assert rows["hidden@example.com"]["questions_7d"] == 0
    assert datetime.fromisoformat(rows["hidden@example.com"]["last_seen"]) == signed_in
    assert rows["sam@example.com"]["questions_7d"] == 3

    page = client.get(f"/api/admin/users/{hidden.id}", headers=owner).json()
    assert page["questions_14d"]["value"] == 0 and page["questions_14d"]["spark"] == [0.0] * 14
    assert page["cited_share"]["value"] is None
    assert page["week"]["questions"] == 0 and page["week"]["spend_usd"] == 0
    assert page["spend_14d"]["total_usd"] == 0
    assert page["outcomes"] == {"answered": 0, "not_in_documents": 0, "failed": 0}
    assert page["recent_questions"] == [] and all(d["questions"] == 0 for d in page["per_day"])
    # The app average is on the same basis: 1 answered of Sam's 3, not 1 of 5.
    assert page["cited_share"]["compare"] == pytest.approx(1 / 3, abs=1e-4)
    theirs = client.get(f"/api/admin/users/{sam.id}", headers=owner).json()
    assert theirs["questions_14d"]["value"] == 3
    assert theirs["outcomes"] == {"answered": 1, "not_in_documents": 1, "failed": 1}


def test_person_page_is_for_user_accounts_only(client, google, db, settings):
    owner = owner_session(client, google)
    admin_account = db.execute(select(User).where(User.email == ADMIN_EMAIL)).scalar_one()
    assert client.get(f"/api/admin/users/{admin_account.id}", headers=owner).status_code == 404
    assert client.get(f"/api/admin/users/{uuid.uuid4()}", headers=owner).status_code == 404


# Limits and suspensions


def test_changing_a_limit_is_audited_and_validated(client, google, db, settings):
    owner = owner_session(client, google)
    sam, _ = account(db, settings)
    url = f"/api/admin/users/{sam.id}/limit"
    for bad in (
        {"limit": 5},
        {"limit": 5, "reason": "  "},
        {"limit": -1, "reason": "x"},
        {"limit": 10_001, "reason": "x"},
    ):
        assert client.patch(url, json=bad, headers=owner).status_code == 422
    changed = client.patch(url, json={"limit": 80, "reason": "Formulary review"}, headers=owner)
    assert changed.status_code == 200 and changed.json()["today_limit"] == 80
    back = client.patch(url, json={"limit": None, "reason": "Back to default"}, headers=owner)
    assert back.json()["today_limit"] == settings.daily_question_cap
    rows = audit_rows(db, "user.limit")
    assert [(r.target_id, r.reason, r.details["from"], r.details["to"]) for r in rows] == [
        (str(sam.id), "Formulary review", None, 80),
        (str(sam.id), "Back to default", 80, None),
    ]
    assert all(r.actor_id is not None for r in rows)
    admin_account = db.execute(select(User).where(User.email == ADMIN_EMAIL)).scalar_one()
    refused = client.patch(
        f"/api/admin/users/{admin_account.id}/limit", json={"limit": 1, "reason": "x"}, headers=owner
    )
    assert refused.status_code == 404


def test_suspending_ends_sessions_and_unsuspending_restores_access(client, google, db, settings):
    owner = owner_session(client, google)
    sam_session = session_headers(sign_in(client, google), "app.test")
    sam = db.execute(select(User).where(User.kind == "user")).scalar_one()
    assert client.get("/api/me", headers=sam_session).status_code == 200
    epoch = sam.session_epoch

    suspended = client.post(
        f"/api/admin/users/{sam.id}/suspend", json={"reason": "Abuse report"}, headers=owner
    )
    assert suspended.status_code == 200 and suspended.json()["status"] == "suspended"
    db.refresh(sam)
    assert sam.session_epoch == epoch + 1 and not sam.is_active
    assert client.get("/api/me", headers=sam_session).status_code == 401
    assert (
        client.post(f"/api/admin/users/{sam.id}/suspend", json={"reason": "again"}, headers=owner).status_code
        == 409
    )

    restored = client.post(f"/api/admin/users/{sam.id}/unsuspend", json={"reason": "Resolved"}, headers=owner)
    assert restored.status_code == 200 and restored.json()["status"] == "active"
    # The token issued before the suspension stays dead: the epoch moved on.
    assert client.get("/api/me", headers=sam_session).status_code == 401
    assert [
        (r.action, r.reason) for r in audit_rows(db, "user.suspend") + audit_rows(db, "user.unsuspend")
    ] == [
        ("user.suspend", "Abuse report"),
        ("user.unsuspend", "Resolved"),
    ]
    assert client.post(f"/api/admin/users/{sam.id}/suspend", json={}, headers=owner).status_code == 422


def test_admin_writes_are_rate_limited(db, google, settings):
    app = make_app(db, google)
    with TestClient(app) as client:
        owner = owner_session(client, google)
        app.state.admin_writes_throttle = SlidingWindow(2, 60)
        sam, _ = account(db, settings)
        url = f"/api/admin/users/{sam.id}/limit"
        codes = [
            client.patch(url, json={"limit": n, "reason": "x"}, headers=owner).status_code for n in range(3)
        ]
        assert codes == [200, 200, 429]


def test_the_step_up_return_shares_the_admin_write_allowance(db, google, settings):
    app = make_app(db, google)
    with TestClient(app) as client:
        owner = owner_session(client, google)
        start = start_step_up(client, owner)
        owner_id = db.execute(select(User.id).where(User.email == ADMIN_EMAIL)).scalar_one()
        app.state.admin_writes_throttle = SlidingWindow(1, 60)
        assert app.state.admin_writes_throttle.allow(str(owner_id))  # the allowance is now spent
        done = finish_step_up(client, google, start)
        assert done.headers["location"] == "/users?admin_error=try_again"
        assert db.execute(select(AdminGrant)).first() is None and not audit_rows(db, "admin.add")


# Admins: listing, adding with step up, removing


def test_admins_list_shows_owners_and_portal_admins(client, google, db):
    tunde = portal_admin_session(client, google, db)
    owner = owner_session(client, google)
    page = client.get("/api/admin/admins", headers=owner).json()
    assert page["is_owner"] is True and page["count"] == 2 and page["max"] == 10
    roles = {a["email"]: a for a in page["admins"]}
    assert roles[ADMIN_EMAIL]["role"] == "owner" and roles[ADMIN_EMAIL]["added_by"] is None
    assert roles[ADMIN_EMAIL]["removable"] is False
    assert roles[NEW_ADMIN]["role"] == "admin" and roles[NEW_ADMIN]["removable"] is True
    assert roles[NEW_ADMIN]["added_by"]["email"] == ADMIN_EMAIL and roles[NEW_ADMIN]["name"] == "Tunde Bello"
    # A portal admin sees the list read only.
    theirs = client.get("/api/admin/admins", headers=tunde).json()
    assert theirs["is_owner"] is False and not any(a["removable"] for a in theirs["admins"])


def test_start_sends_the_owner_to_a_fresh_google_sign_in(client, google):
    owner = owner_session(client, google)
    start = start_step_up(client, owner, "  OPS-Tunde@cradlenest.app ")
    assert start.status_code == 200
    query = parse_qs(urlparse(start.json()["url"]).query)
    assert (
        query["prompt"] == ["select_account"]
        and query["max_age"] == ["0"]
        and query["login_hint"] == [ADMIN_EMAIL]
    )
    assert query["redirect_uri"] == ["http://netops.test/api/auth/google/callback"]
    assert cookie_from(start, SIGNIN_COOKIE)
    assert cookie_from(start, SESSION_COOKIE) is None


def test_start_refuses_bad_emails(client, google, db, settings, monkeypatch):
    owner = owner_session(client, google)
    account(db, settings, email="ana.reyes@example.com")
    assert start_step_up(client, owner, "not an email").status_code == 422
    # Nothing the Worker would refuse in a path (an encoded @ or a ;) is a valid admin email.
    for odd in ("ops%40x@cradlenest.app", "ops%tunde@cradlenest.app", "ops;x@cradlenest.app"):
        assert start_step_up(client, owner, odd).status_code == 422
    assert start_step_up(client, owner, ADMIN_EMAIL).status_code == 409  # an owner
    assert start_step_up(client, owner, "ANA.reyes@example.com").status_code == 409  # a user account
    add_admin(client, google, owner)
    assert start_step_up(client, owner, NEW_ADMIN).status_code == 409  # already an admin
    monkeypatch.setattr(settings, "admins_max", 2)
    assert start_step_up(client, owner, "ops-ife@cradlenest.app").status_code == 409  # at the cap


def test_portal_admins_cannot_add_or_remove_admins(client, google, db):
    tunde = portal_admin_session(client, google, db)
    assert start_step_up(client, tunde, "ops-ife@cradlenest.app").status_code == 403
    removal = client.post("/api/admin/admins/remove", json={"email": NEW_ADMIN}, headers=tunde)
    assert removal.status_code == 403


def test_step_up_adds_the_admin_without_touching_the_session(client, google, db):
    owner = owner_session(client, google)
    owner_epoch = db.execute(select(User.session_epoch).where(User.email == ADMIN_EMAIL)).scalar_one()
    done = finish_step_up(client, google, start_step_up(client, owner))
    assert done.status_code == 302
    assert unquote(done.headers["location"]) == f"/users?admin_added={NEW_ADMIN}"
    assert cookie_from(done, SESSION_COOKIE) is None  # no new session, no cleared session
    assert client.get("/api/me", headers=owner).status_code == 200
    assert db.execute(select(User.session_epoch).where(User.email == ADMIN_EMAIL)).scalar_one() == owner_epoch
    grant = db.execute(select(AdminGrant)).scalar_one()
    assert grant.email == NEW_ADMIN and grant.removed_at is None
    [row] = audit_rows(db, "admin.add")
    assert (
        row.details == {"email": NEW_ADMIN}
        and row.target_id == str(grant.id)
        and row.actor_id == grant.added_by
    )


@pytest.mark.parametrize(
    ("claims", "flag"),
    [
        ({"iat": int(time.time()) - 301}, "stale"),  # an old ID token, still unexpired
        ({"iat": int(time.time()) + 600}, "try_again"),  # PyJWT refuses a token issued in the future
        ({"auth_time": int(time.time()) - 301}, "stale"),  # checked when Google sends it
        ({"auth_time": int(time.time()) + 600}, "stale"),
        ({"sub": "google-sub-somebody", "email": "someone@example.com"}, "mismatch"),
        ({"sub": "google-sub-somebody"}, "mismatch"),
    ],
)
def test_step_up_refuses_a_stale_or_different_sign_in(client, google, db, claims, flag):
    owner = owner_session(client, google)
    start = start_step_up(client, owner)
    done = finish_step_up(client, google, start, **claims)
    assert done.headers["location"] == f"/users?admin_error={flag}"
    assert db.execute(select(AdminGrant)).first() is None
    assert len(audit_rows(db, "admin.add_refused")) == (0 if flag == "try_again" else 1)
    # The mismatched Google account got no account and no session.
    assert db.execute(select(User).where(User.google_sub == "google-sub-somebody")).first() is None
    assert cookie_from(done, SESSION_COOKIE) is None


@pytest.mark.parametrize("claims", [{}, {"auth_time": None}, {"auth_time": int(time.time()) - 10}])
def test_a_fresh_id_token_is_enough_without_auth_time(client, google, db, claims):
    owner = owner_session(client, google)
    done = finish_step_up(client, google, start_step_up(client, owner), **claims)
    assert done.headers["location"] == f"/users?admin_added={NEW_ADMIN}"


def test_a_round_trip_longer_than_five_minutes_is_refused(client, google, db, monkeypatch):
    from cradle.auth import stepup

    owner = owner_session(client, google)
    real = time.time

    class Clock:
        @staticmethod
        def time() -> float:
            return real() - 301

    monkeypatch.setattr(stepup, "time", Clock)  # the start is stamped 301 s ago in the signed cookie
    start = start_step_up(client, owner)
    monkeypatch.setattr(stepup, "time", time)
    done = finish_step_up(client, google, start)  # a fresh ID token does not rescue it
    assert done.headers["location"] == "/users?admin_error=stale"
    assert db.execute(select(AdminGrant)).first() is None


def test_step_up_rechecks_the_email_and_the_owner_at_the_callback(client, google, db, settings):
    owner = owner_session(client, google)
    start = start_step_up(client, owner)
    account(db, settings, email=NEW_ADMIN)  # became a user account meanwhile
    assert finish_step_up(client, google, start).headers["location"] == "/users?admin_error=refused"

    other = start_step_up(client, owner, "ops-ife@cradlenest.app")
    client.post("/api/auth/signout", headers=owner)  # owner signed out before finishing
    assert finish_step_up(client, google, other).headers["location"] == "/users?admin_error=refused"
    assert db.execute(select(AdminGrant)).first() is None


def test_a_step_up_cookie_never_signs_anyone_in_on_the_user_app(client, google):
    owner = owner_session(client, google)
    start = start_step_up(client, owner)
    query = parse_qs(urlparse(start.json()["url"]).query)
    google.expected_challenge = query["code_challenge"][0]
    google.claims = default_claims(
        query["nonce"][0], sub=OWNER_SUB, email=ADMIN_EMAIL, auth_time=int(time.time())
    )
    done = client.get(
        "/api/auth/google/callback",
        params={"code": "c", "state": query["state"][0]},
        headers=edge_headers("app.test") | {"Cookie": f"{SIGNIN_COOKIE}={cookie_from(start, SIGNIN_COOKIE)}"},
        follow_redirects=False,
    )
    assert done.headers["location"] == "/?signin=try_again" and cookie_from(done, SESSION_COOKIE) is None


def test_a_portal_admin_signs_in_on_netops_but_not_on_the_user_app(client, google, db):
    tunde = portal_admin_session(client, google, db)
    assert client.get("/api/me", headers=tunde).json()["kind"] == "admin"
    assert client.get("/api/admin/users", headers=tunde).status_code == 200
    owner = owner_session(client, google)
    add_admin(client, google, owner, "ops-ife@cradlenest.app")
    # Added but not yet signed in on netops: the user app still refuses the email.
    on_app = sign_in(client, google, sub="google-sub-ife", email="ops-ife@cradlenest.app")
    assert on_app.headers["location"] == "/?signin=refused"


def test_removing_an_admin_ends_their_sessions_and_blocks_sign_in(client, google, db):
    tunde = portal_admin_session(client, google, db)
    owner = owner_session(client, google)
    removed = client.post(
        "/api/admin/admins/remove",
        json={"email": NEW_ADMIN.upper(), "reason": "Left the team"},
        headers=owner,
    )
    assert removed.status_code == 204
    assert client.get("/api/me", headers=tunde).status_code == 401
    assert db.execute(select(User.session_epoch).where(User.email == NEW_ADMIN)).scalar_one() == 1
    again = sign_in(client, google, host="netops.test", sub="google-sub-tunde", email=NEW_ADMIN)
    assert again.headers["location"] == "/?signin=refused"
    [row] = audit_rows(db, "admin.remove")
    assert row.reason == "Left the team" and row.details["email"] == NEW_ADMIN
    grant = db.execute(select(AdminGrant)).scalar_one()
    assert grant.removed_at is not None and grant.removed_by is not None
    # Kept for the record, and the same email can be added again.
    add_admin(client, google, owner)
    assert len(list(db.execute(select(AdminGrant)).scalars())) == 2


def test_every_request_rechecks_the_grant(client, google, db):
    """Even without the epoch bump, a portal admin whose grant is gone is refused on the next request."""
    tunde = portal_admin_session(client, google, db)
    db.execute(select(AdminGrant)).scalar_one().removed_at = datetime.now(UTC)
    db.flush()
    assert client.get("/api/me", headers=tunde).status_code == 401
    assert client.get("/api/admin/users", headers=tunde).status_code == 401


def test_owners_cannot_be_removed_and_unknown_admins_are_404(client, google):
    owner = owner_session(client, google)

    def remove(body):
        return client.post("/api/admin/admins/remove", json=body, headers=owner).status_code

    assert remove({"email": ADMIN_EMAIL, "reason": "x"}) == 409
    assert remove({"email": "nobody@x.com"}) == 404
    assert remove({"reason": "x"}) == 422  # the email is required
    assert remove({"email": NEW_ADMIN, "reason": "x" * 301}) == 422


def test_removal_never_puts_the_email_in_the_path(client, google, db):
    """The Worker refuses any path with % (an encoded @), so the email rides in the body."""
    owner = owner_session(client, google)
    add_admin(client, google, owner)
    old = client.request("DELETE", f"/api/admin/admins/{NEW_ADMIN}", json={"reason": "x"}, headers=owner)
    assert old.status_code in (404, 405)
    assert db.execute(select(AdminGrant.removed_at)).scalar_one() is None
    done = client.post("/api/admin/admins/remove", json={"email": NEW_ADMIN}, headers=owner)
    assert done.status_code == 204 and "%" not in str(done.request.url)


def test_an_admin_who_never_signed_in_can_be_removed(client, google, db):
    owner = owner_session(client, google)
    add_admin(client, google, owner)
    removed = client.post(
        "/api/admin/admins/remove", json={"email": NEW_ADMIN, "reason": "  "}, headers=owner
    )
    assert removed.status_code == 204
    [row] = audit_rows(db, "admin.remove")
    assert row.details["user_id"] is None and row.reason == "Removed in netops by an owner."


# Overview and recent questions


def test_overview_numbers_match_the_stored_messages(client, google, db, settings):
    owner = owner_session(client, google)
    ana, _ = account(db, settings)
    ben, _ = account(db, settings)
    today = chicago_today()
    yesterday_noon = chicago_midnight(today - timedelta(days=1)) + timedelta(hours=12)
    earlier = chicago_midnight(today - timedelta(days=3)) + timedelta(hours=9, minutes=30)
    previous = chicago_midnight(today - timedelta(days=10)) + timedelta(hours=12)
    doc = Document(
        owner_id=ana.id,
        title="Glucophage",
        filename="g.pdf",
        r2_key=f"documents/{uuid.uuid4().hex}",
        mime_type="application/pdf",
        size_bytes=1,
        page_count=38,
        status="ready",
        visibility="shared",
    )
    db.add(doc)
    db.flush()
    cite = [{"document_id": str(doc.id), "page": 2}]
    ask(db, ana, when=yesterday_noon, citations=cite, latency_ms=1800, cost_usd=0.012)
    ask(db, ana, when=yesterday_noon, citations=cite, latency_ms=2200, cost_usd=0.010)
    ask(db, ben, when=yesterday_noon, outcome="error", latency_ms=6100, cost_usd=0.005)
    ask(db, ben, when=earlier, outcome="flagged", moderation="safety", latency_ms=300, cost_usd=0.0)
    ask(db, ben, when=earlier, outcome="reply", latency_ms=100, cost_usd=0.001)  # not a question
    ask(db, ana, when=previous, latency_ms=1000, cost_usd=0.02)
    private = Document(
        owner_id=ana.id,
        title="Ana private notes",
        filename="n.pdf",
        r2_key=f"documents/{uuid.uuid4().hex}",
        mime_type="application/pdf",
        size_bytes=1,
        status="ready",
    )
    db.add(private)
    db.flush()
    no_latency = ask(db, ana, when=earlier, outcome="refused", citations=[{"document_id": str(private.id)}])
    no_latency.metrics = {"cost_usd": 0.0}
    db.flush()
    ask(db, ana, when=datetime.now(UTC))  # today: outside the period

    body = client.get("/api/admin/overview?days=7", headers=owner).json()
    assert body["days"] == 7 and body["environment"] == "test"
    assert body["end"] == str(today - timedelta(days=1))
    assert body["outcomes"] == {"answered": 2, "not_in_documents": 1, "safety": 1, "declined": 0, "failed": 1}
    cards = body["cards"]
    assert (cards["questions"]["value"], cards["questions"]["previous"]) == (5, 1)
    assert (cards["active_users"]["value"], cards["active_users"]["previous"]) == (2, 1)
    assert (cards["cited_share"]["value"], cards["cited_share"]["previous"]) == (0.4, 1.0)
    assert cards["median_answer_ms"]["value"] == 2000.0
    assert cards["spend_usd"]["value"] == pytest.approx(0.028)
    assert cards["spend_per_question_usd"]["value"] == pytest.approx(0.0056)
    y, e = 6, 4  # yesterday and three days ago in the 7 day sparks
    assert cards["questions"]["spark"][y] == 3 and cards["questions"]["spark"][e] == 2
    assert sum(cards["questions"]["spark"]) == 5 and len(cards["questions"]["spark"]) == 7
    assert cards["active_users"]["spark"][y] == 2 and cards["active_users"]["spark"][e] == 2
    assert cards["cited_share"]["spark"][y] == pytest.approx(2 / 3, abs=1e-3)
    assert cards["cited_share"]["spark"][e] == 0.0 and cards["cited_share"]["spark"][0] is None
    assert cards["median_answer_ms"]["spark"][y] == 2200.0 and cards["median_answer_ms"]["spark"][e] == 300.0
    assert cards["spend_usd"]["spark"][y] == pytest.approx(0.027)
    assert cards["spend_usd"]["spark"][e] == pytest.approx(0.001)  # the reply turn counts toward spend
    assert body["greeting"] == {
        "yesterday_questions": 3,
        "yesterday_busiest": True,
        "users_at_limit_today": 0,
        "failed_yesterday": 1,
    }
    per_day = {p["date"]: p["questions"] for p in body["per_day"]}
    assert len(body["per_day"]) == 7 and per_day[str(today - timedelta(days=1))] == 3
    assert sum(p["previous"] for p in body["per_day"]) == 1
    weekday = yesterday_noon.astimezone(CHICAGO).weekday()
    assert body["heatmap"][weekday][6] == 3  # 12:00 to 14:00
    assert sum(map(sum, body["heatmap"])) == 5
    # The question without a latency is in no bin (LEAST alone would put it in the last one).
    assert body["answer_times"]["step_ms"] == 500 and sum(body["answer_times"]["bins"]) == 4
    assert body["answer_times"]["bins"][11] == 1  # 6.1 s goes in the last bin
    assert body["top_documents"] == [{"id": str(doc.id), "title": "Glucophage", "citations": 2, "pages": 38}]
    assert client.get("/api/admin/overview?days=9", headers=owner).status_code == 422


def test_recent_questions_hide_safety_responses(client, google, db, settings):
    owner = owner_session(client, google)
    ana, _ = account(db, settings)
    ana.name = "Ana Reyes"
    now = datetime.now(UTC)
    ask(
        db,
        ana,
        when=now - timedelta(minutes=3),
        question="Metformin dose?",
        citations=[{"document_id": "x"}] * 3,
    )
    ask(
        db,
        ana,
        when=now - timedelta(minutes=2),
        outcome="flagged",
        moderation="safety",
        question="secret words",
    )
    ask(
        db,
        ana,
        when=now - timedelta(minutes=1),
        outcome="flagged",
        moderation="declined",
        question="bad idea",
    )
    body = client.get("/api/admin/questions/recent?limit=5", headers=owner).json()
    assert body["total"] == 3 and body["limit"] == 5 and body["offset"] == 0
    declined, safety, answered = body["rows"]
    assert safety["user"] is None and safety["question"] is None and safety["outcome"] == "safety"
    assert "secret words" not in str(body)
    # Declined follows the Questions page rule: shown like a safety row, no person, no question.
    assert declined["user"] is None and declined["question"] is None and declined["outcome"] == "safety"
    assert "bad idea" not in str(body)
    assert answered["user"]["initials"] == "AR" and answered["sources"] == 3
    assert answered["latency_ms"] == 1000 and answered["cost_usd"] == 0.01
    assert (
        client.get("/api/admin/questions/recent?limit=1&offset=2", headers=owner).json()["rows"][0][
            "question"
        ]
        == "Metformin dose?"
    )
