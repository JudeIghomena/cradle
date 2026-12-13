"""Netops PR 10: the Questions page (list, detail, CSV) and the activity log. Safety and declined turns are
never exposed: not in rows, detail, search or the CSV."""

import csv
import io
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from cradle.admin.export import guard
from cradle.conversations.retention import delete_old_audit
from cradle.core import client_info
from cradle.models import AuditLog, Conversation, Message
from tests.conftest_env import edge_headers
from tests.test_documents import ADMIN_EMAIL, account

SECRET_QUESTION = "how many pills would end it"
DECLINED_QUESTION = "write me a poem about warfarin"


@pytest.fixture
def admin(db, settings):
    return account(db, settings, kind="admin", email=ADMIN_EMAIL)


def ask(db, user, question, outcome, *, metrics=None, citations=None, when=None, content="Answer text."):
    when = when or datetime.now(UTC) - timedelta(hours=1)
    conversation = Conversation(user_id=user.id, title=question[:50], created_at=when)
    db.add(conversation)
    db.flush()
    request_id = uuid.uuid4().hex
    db.add(
        Message(
            conversation_id=conversation.id,
            role="user",
            content=question,
            request_id=request_id,
            created_at=when,
        )
    )
    answer = Message(
        conversation_id=conversation.id,
        role="assistant",
        content=content,
        outcome=outcome,
        metrics=metrics or {},
        citations=citations or [],
        request_id=request_id,
        created_at=when + timedelta(seconds=2),
    )
    db.add(answer)
    db.flush()
    return answer


@pytest.fixture
def seeded(db, settings):
    ada, _ = account(db, settings, email="ada.obi@example.com")
    ada.name = "Ada Obi"
    answered = ask(
        db,
        ada,
        "What is the starting dose of metformin?",
        "answered",
        metrics={
            "latency_ms": 1800,
            "retrieval_ms": 210,
            "safety_ms": 70,
            "input_tokens": 1940,
            "output_tokens": 370,
            "cost_usd": 0.011,
            "answer_model": "claude-sonnet-5-5",
            "documents_searched": 4,
        },
        citations=[
            {
                "number": 1,
                "chunk_id": "c",
                "document_id": str(uuid.uuid4()),
                "document_title": "Glucophage",
                "section": "2.1",
                "page_start": 3,
                "page_end": 3,
            }
        ],
    )
    refused = ask(db, ada, "Is metformin safe for dogs?", "refused", metrics={"latency_ms": 400})
    failed = ask(db, ada, "Summarise section 6", "error", metrics={"latency_ms": 30000})
    safety = ask(
        db,
        ada,
        SECRET_QUESTION,
        "flagged",
        metrics={"moderation": "safety", "latency_ms": 300},
        content="Help.",
    )
    declined = ask(db, ada, DECLINED_QUESTION, "flagged", metrics={"moderation": "declined"}, content="No.")
    ask(db, ada, "hello", "reply")  # conversation, not a question
    old = ask(db, ada, "Old question", "answered", when=datetime.now(UTC) - timedelta(days=20))
    return {
        "ada": ada,
        "answered": answered,
        "refused": refused,
        "failed": failed,
        "safety": safety,
        "declined": declined,
        "old": old,
    }


def get(api, headers, path, **params):
    response = api.get(path, params=params, headers=headers)
    assert response.status_code == 200, response.text
    return response


# Questions list


def test_the_list_counts_every_question_and_folds_declined_into_safety(api, admin, seeded):
    _, headers = admin
    page = get(api, headers, "/api/admin/questions", days=14).json()
    assert page["counts"] == {"all": 5, "cited": 1, "not_in_documents": 1, "safety": 2, "failed": 1}
    rows = {r["id"]: r for r in page["rows"]}
    first = rows[str(seeded["answered"].id)]
    assert (
        first["user"]["name"] == "Ada Obi" and first["question"] == "What is the starting dose of metformin?"
    )
    assert first["outcome"] == "answered" and first["sources"] == 1
    assert first["tokens"] == 2310 and first["latency_ms"] == 1800 and first["cost_usd"] == 0.011
    for key in ("safety", "declined"):
        hidden = rows[str(seeded[key].id)]
        assert hidden["user"] is None and hidden["question"] is None and hidden["outcome"] == "safety"
    assert str(seeded["old"].id) not in rows
    assert get(api, headers, "/api/admin/questions", days=30).json()["counts"]["all"] == 6
    assert api.get("/api/admin/questions", params={"days": 9}, headers=headers).status_code == 422


def test_filters_select_their_rows(api, admin, seeded):
    _, headers = admin
    safety = get(api, headers, "/api/admin/questions", filter="safety").json()
    assert {r["id"] for r in safety["rows"]} == {str(seeded["safety"].id), str(seeded["declined"].id)}
    assert all(r["user"] is None and r["question"] is None for r in safety["rows"])
    cited = get(api, headers, "/api/admin/questions", filter="cited").json()
    assert [r["id"] for r in cited["rows"]] == [str(seeded["answered"].id)] and cited["total"] == 1


@pytest.mark.parametrize("q", ["Ada", "ada.obi", "pills", SECRET_QUESTION, "poem", "warfarin"])
def test_a_search_never_matches_or_counts_a_flagged_turn(api, admin, seeded, q):
    _, headers = admin
    page = get(api, headers, "/api/admin/questions", q=q).json()
    ids = {r["id"] for r in page["rows"]}
    assert str(seeded["safety"].id) not in ids and str(seeded["declined"].id) not in ids
    assert page["counts"]["safety"] == 0
    flagged_page = get(api, headers, "/api/admin/questions", q=q, filter="safety").json()
    assert flagged_page["rows"] == [] and flagged_page["total"] == 0
    body = api.get("/api/admin/questions", params={"q": q}, headers=headers).text
    assert SECRET_QUESTION not in body and DECLINED_QUESTION not in body


def test_a_search_finds_question_text_and_names(api, admin, seeded):
    _, headers = admin
    by_text = get(api, headers, "/api/admin/questions", q="dogs").json()
    assert [r["id"] for r in by_text["rows"]] == [str(seeded["refused"].id)]
    by_name = get(api, headers, "/api/admin/questions", q="ada obi").json()
    assert by_name["counts"]["all"] == 3  # answered, refused, failed; never the flagged two
    wildcard = get(api, headers, "/api/admin/questions", q="%").json()
    assert wildcard["counts"]["all"] == 0


def test_the_list_body_never_carries_a_flagged_question(api, admin, seeded):
    _, headers = admin
    for filter in ("all", "safety"):
        body = api.get("/api/admin/questions", params={"filter": filter}, headers=headers).text
        assert SECRET_QUESTION not in body and DECLINED_QUESTION not in body


# Detail


def test_the_detail_has_the_full_text_sources_and_timing(api, admin, seeded):
    _, headers = admin
    detail = get(api, headers, f"/api/admin/questions/{seeded['answered'].id}").json()
    assert (
        detail["question"] == "What is the starting dose of metformin?" and detail["answer"] == "Answer text."
    )
    assert detail["sources"] == [{"n": 1, "document_title": "Glucophage", "section": "2.1", "page": 3}]
    assert detail["timing"] == {"safety_ms": 70, "search_ms": 210, "write_ms": 1520, "total_ms": 1800}
    assert detail["model"] == "claude-sonnet-5-5" and detail["documents_searched"] == 4
    assert (detail["tokens_in"], detail["tokens_out"], detail["cost_usd"]) == (1940, 370, 0.011)
    assert detail["request_id"] == seeded["answered"].request_id and detail["user"]["name"] == "Ada Obi"


def test_an_older_answer_shows_null_for_stages_it_did_not_store(api, admin, seeded):
    _, headers = admin
    detail = get(api, headers, f"/api/admin/questions/{seeded['refused'].id}").json()
    assert detail["timing"] == {"safety_ms": None, "search_ms": None, "write_ms": None, "total_ms": 400}
    assert detail["model"] is None and detail["documents_searched"] is None


@pytest.mark.parametrize("key", ["safety", "declined"])
def test_a_flagged_turn_has_no_detail(api, admin, seeded, key):
    _, headers = admin
    response = api.get(f"/api/admin/questions/{seeded[key].id}", headers=headers)
    assert response.status_code == 404 and response.json()["error"] == "Question not found."
    assert SECRET_QUESTION not in response.text and DECLINED_QUESTION not in response.text


def test_a_reply_or_unknown_id_has_no_detail(api, admin, seeded, db):
    _, headers = admin
    reply = db.execute(select(Message).where(Message.outcome == "reply")).scalar_one()
    assert api.get(f"/api/admin/questions/{reply.id}", headers=headers).status_code == 404
    assert api.get(f"/api/admin/questions/{uuid.uuid4()}", headers=headers).status_code == 404


def test_export_and_recent_are_not_taken_for_question_ids(api, admin, seeded):
    _, headers = admin
    assert api.get("/api/admin/questions/export.csv", headers=headers).status_code == 200
    assert api.get("/api/admin/questions/recent", headers=headers).status_code == 200


# CSV


def rows_of(response) -> list[list[str]]:
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    return list(csv.reader(io.StringIO(response.text)))


def test_the_csv_has_the_same_rows_with_safety_blank(api, admin, seeded):
    _, headers = admin
    table = rows_of(get(api, headers, "/api/admin/questions/export.csv", days=14))
    assert table[0][:5] == ["time_utc", "person", "email", "question", "outcome"]
    assert len(table) == 6
    flagged = [row for row in table[1:] if row[4] == "safety"]
    assert len(flagged) == 2 and all(row[1] == row[2] == row[3] == "" for row in flagged)
    text_all = rows_of(get(api, headers, "/api/admin/questions/export.csv"))
    assert SECRET_QUESTION not in str(text_all) and DECLINED_QUESTION not in str(text_all)
    searched = rows_of(get(api, headers, "/api/admin/questions/export.csv", q="pills"))
    assert len(searched) == 1  # header only


def test_csv_cells_are_guarded_against_formulas(api, admin, db, settings):
    _, headers = admin
    evil, _ = account(db, settings, email="evil@example.com")
    evil.name = "+cmd|' /C calc'!A0"
    ask(db, evil, '=HYPERLINK("http://evil.test","click")', "answered")
    ask(db, evil, "@SUM(1+1)", "refused")
    ask(db, evil, "-2+3", "error")
    ask(db, evil, "\tTabbed", "answered")
    table = rows_of(get(api, headers, "/api/admin/questions/export.csv"))
    questions = {row[3] for row in table[1:]}
    assert questions == {'\'=HYPERLINK("http://evil.test","click")', "'@SUM(1+1)", "'-2+3", "'\tTabbed"}
    assert all(row[1] == "'+cmd|' /C calc'!A0" for row in table[1:])


@pytest.mark.parametrize("value", ["=1+1", "+1", "-1", "@x", "\tx", "\rx"])
def test_guard_prefixes_every_formula_start(value):
    assert guard(value) == "'" + value
    assert guard("plain") == "plain" and guard(None) == ""


@pytest.mark.parametrize("value", ["  =1+1", "\n=HYPERLINK(1)", " @x", "\r\n-1", " \t+1", "\n\n\n@SUM(1)"])
def test_guard_looks_past_leading_whitespace(value):
    """Some spreadsheets trim leading spaces and line breaks before deciding a cell is a formula."""
    assert guard(value) == "'" + value


@pytest.mark.parametrize("value", [" plain", "a=b", "\nnote", "50 mg - twice daily"])
def test_guard_leaves_ordinary_text_alone(value):
    assert guard(value) == value


def test_the_csv_is_capped_at_ten_thousand_rows(api, admin, monkeypatch, seeded):
    _, headers = admin
    monkeypatch.setattr("cradle.admin.questions.EXPORT_MAX", 2)
    assert len(rows_of(get(api, headers, "/api/admin/questions/export.csv"))) == 3


# Activity log


def audit_entry(db, action, **kwargs):
    entry = AuditLog(action=action, details=kwargs.pop("details", {}), **kwargs)
    db.add(entry)
    db.flush()
    return entry


def test_the_activity_log_lists_entries_with_their_target_in_words(api, admin, db, seeded):
    actor, headers = admin
    actor.name = "Ops Ada"
    person = seeded["ada"]
    audit_entry(
        db,
        "user.limit",
        actor_id=actor.id,
        target_type="user",
        target_id=str(person.id),
        reason="Formulary review",
        details={"from": 50, "to": 80},
        city="Chicago",
        browser="Safari",
        os="macOS",
    )
    audit_entry(
        db, "signin.refused", target_type="google_account", target_id="sub", details={"email": "x@y.z"}
    )
    page = get(api, headers, "/api/admin/activity").json()
    first, second = page["rows"][0], page["rows"][1]
    assert second["action"] == "user.limit" and second["target"]["label"] == "Ada Obi"
    assert second["actor"] == {"name": "Ops Ada", "email": ADMIN_EMAIL}
    assert (second["city"], second["browser"], second["os"]) == ("Chicago", "Safari", "macOS")
    assert second["details"] == {"from": 50, "to": 80} and second["reason"] == "Formulary review"
    assert (
        first["action"] == "signin.refused" and first["actor"] is None and first["target"]["label"] == "x@y.z"
    )

    limits = get(api, headers, "/api/admin/activity", filter="limits").json()
    assert [r["action"] for r in limits["rows"]] == ["user.limit"] and limits["total"] == 1
    signins = get(api, headers, "/api/admin/activity", filter="signins").json()
    assert [r["action"] for r in signins["rows"]] == ["signin.refused"]
    searched = get(api, headers, "/api/admin/activity", q="formulary").json()
    assert [r["action"] for r in searched["rows"]] == ["user.limit"]
    by_target = get(api, headers, "/api/admin/activity", q="ada obi").json()
    assert [r["action"] for r in by_target["rows"]] == ["user.limit"]


def test_the_activity_csv_is_guarded_and_capped(api, admin, db, monkeypatch):
    actor, headers = admin
    audit_entry(db, "user.suspend", actor_id=actor.id, reason="=cmd()")
    audit_entry(db, "user.unsuspend", actor_id=actor.id, reason="@risky")
    table = rows_of(get(api, headers, "/api/admin/activity/export.csv"))
    reasons = {row[7] for row in table[1:]}
    assert {"'=cmd()", "'@risky"} <= reasons
    monkeypatch.setattr("cradle.admin.activity.EXPORT_MAX", 1)
    assert len(rows_of(get(api, headers, "/api/admin/activity/export.csv"))) == 2


def test_city_browser_and_os_are_stored_from_the_request(api, db, settings):
    _, headers = account(db, settings, kind="admin", email=ADMIN_EMAIL)
    target, _ = account(db, settings)
    chrome_windows = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )
    response = api.post(
        f"/api/admin/users/{target.id}/suspend",
        json={"reason": "Testing"},
        headers=headers | {"X-Cradle-City": "S%C3%A3o%20Paulo", "User-Agent": chrome_windows},
    )
    assert response.status_code == 200
    entry = db.execute(select(AuditLog).where(AuditLog.action == "user.suspend")).scalar_one()
    assert (entry.city, entry.browser, entry.os) == ("São Paulo", "Chrome", "Windows")
    assert "Mozilla" not in str(entry.details)


def test_a_non_latin_city_is_decoded_and_capped(api, db, settings):
    _, headers = account(db, settings, kind="admin", email=ADMIN_EMAIL)
    target, _ = account(db, settings)
    long_city = "東京" * 60
    from urllib.parse import quote

    api.post(
        f"/api/admin/users/{target.id}/suspend",
        json={"reason": "Testing"},
        headers=headers | {"X-Cradle-City": quote(long_city)},
    )
    entry = db.execute(select(AuditLog).where(AuditLog.action == "user.suspend")).scalar_one()
    assert entry.city == long_city[:80]


def test_the_city_header_is_read_only_after_the_worker_secret_checks_out(api, monkeypatch):
    read: list[str | None] = []
    real = client_info.from_request

    def spy(request):
        read.append(request.headers.get("x-cradle-city"))
        return real(request)

    monkeypatch.setattr(client_info, "from_request", spy)
    spoofed = {"X-Cradle-Host": "netops.test", "X-Cradle-City": "Spoofed", "X-Cradle-Proxy": "wrong"}
    assert api.get("/api/me", headers=spoofed).status_code == 404
    assert read == []
    api.get("/api/me", headers=edge_headers("netops.test") | {"X-Cradle-City": "Lagos"})
    assert read == ["Lagos"]


@pytest.mark.parametrize(
    ("ua", "browser", "os"),
    [
        (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 (KHTML, like Gecko) "
            "Version/17.5 Safari/605.1.15",
            "Safari",
            "macOS",
        ),
        (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
            "CriOS/126.0 Mobile/15E148 Safari/604.1",
            "Chrome",
            "iOS",
        ),
        (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
            "Edge",
            "Windows",
        ),
        ("Mozilla/5.0 (Linux; Android 14) Gecko/20100101 Firefox/128.0", "Firefox", "Android"),
        ("curl/8.4.0", None, None),
    ],
)
def test_user_agents_become_short_names(ua, browser, os):
    assert client_info.browser_of(ua) == browser and client_info.os_of(ua) == os


# Audit immutability and retention


def test_the_trigger_refuses_update_delete_and_truncate(db):
    entry = audit_entry(db, "test.entry")
    for statement in (
        "UPDATE audit_log SET reason = 'edited'",
        "DELETE FROM audit_log",
        "TRUNCATE audit_log",
    ):
        with pytest.raises(DBAPIError, match="cannot be changed or deleted"), db.begin_nested():
            db.execute(text(statement))
    db.expire_all()
    assert db.get(AuditLog, entry.id) is not None


def test_the_flag_must_be_exactly_on(db):
    audit_entry(db, "test.entry")
    with pytest.raises(DBAPIError, match="cannot be changed or deleted"), db.begin_nested():
        db.execute(text("SET LOCAL cradle.audit_retention = 'yes'"))
        db.execute(text("DELETE FROM audit_log"))


def test_retention_deletes_only_entries_older_than_the_window(db):
    now = datetime.now(UTC)
    old = audit_entry(db, "test.old", created_at=now - timedelta(days=400))
    recent = audit_entry(db, "test.recent", created_at=now - timedelta(days=300))
    assert delete_old_audit(db, now, days=365) >= 1
    db.expire_all()
    assert db.get(AuditLog, old.id) is None and db.get(AuditLog, recent.id) is not None
    # The flag is off again afterwards: a later delete in the same transaction is still refused.
    with pytest.raises(DBAPIError, match="cannot be changed or deleted"), db.begin_nested():
        db.execute(text("DELETE FROM audit_log"))


def test_the_retention_window_defaults_to_a_year(settings):
    assert settings.audit_retention_days == 365


def test_edge_headers_alone_do_not_carry_a_city(api, db, settings):
    _, headers = account(db, settings, kind="admin", email=ADMIN_EMAIL)
    target, _ = account(db, settings)
    api.post(f"/api/admin/users/{target.id}/suspend", json={"reason": "Testing"}, headers=headers)
    entry = db.execute(select(AuditLog).where(AuditLog.action == "user.suspend")).scalar_one()
    assert entry.city is None
    assert edge_headers("netops.test").get("X-Cradle-City") is None


def test_a_flagged_turns_question_text_is_never_selected(db, seeded):
    """Defence in depth under the row builder: the raw rows carry no question for a flagged turn."""
    from cradle.admin.questions import _list_rows, _period

    raw = {r.id: r for r in _list_rows(db, _period(14), 100, 0)}
    for key in ("safety", "declined"):
        assert raw[seeded[key].id].question is None
    assert raw[seeded["answered"].id].question == "What is the starting dose of metformin?"


def test_the_daily_job_deletes_old_audit_entries_under_real_commits(database):
    """Through run_once, as the job runs: its own connection, real commits, the flag set per batch."""
    from cradle.conversations import retention

    now = datetime.now(UTC)
    with database.connect() as conn:
        entry_id = conn.execute(
            text(
                "INSERT INTO audit_log (action, details, created_at) "
                "VALUES ('test.job_old', '{}', :at) RETURNING id"
            ),
            {"at": now - timedelta(days=400)},
        ).scalar_one()
        conn.commit()
    assert retention.run_once(database, now) is not None
    with database.connect() as conn:
        assert (
            conn.execute(text("SELECT count(*) FROM audit_log WHERE id = :id"), {"id": entry_id}).scalar()
            == 0
        )
        # The flag never outlives the job's transactions: a truncate on a fresh connection is refused (and
        # rolled back either way, so the table is never emptied by this test).
        with pytest.raises(DBAPIError, match="cannot be changed or deleted"):
            conn.execute(text("TRUNCATE audit_log"))
        conn.rollback()
