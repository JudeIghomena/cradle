"""Grand Masters phase 3 fixes: the upload cap under the user row lock, reopening a conversation in a
constant number of queries, the shared per person read allowance, and admins answered 404 on user routes
before any validation."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import event

from cradle.core.throttle import SlidingWindow
from cradle.models import Message
from tests.test_conversations import NOW, chat, chunks_of, citation
from tests.test_documents import ADMIN_EMAIL, PDF, account, upload
from tests.test_retrieval import add_document

TOO_MANY = "Too many requests. Wait a minute and try again."


@pytest.fixture
def ana(db, settings):
    return account(db, settings)


@pytest.fixture
def ben(db, settings):
    return account(db, settings)


@pytest.fixture
def ada(db, settings):
    return account(db, settings, kind="admin", email=ADMIN_EMAIL)


class Statements:
    """Every SQL statement the test's connection runs while the block is open."""

    def __init__(self, db):
        self.connection = db.connection()
        self.sql: list[str] = []

    def _record(self, conn, cursor, statement, parameters, context, executemany):
        self.sql.append(" ".join(statement.split()))

    def __enter__(self):
        event.listen(self.connection, "before_cursor_execute", self._record)
        return self

    def __exit__(self, *exc):
        event.remove(self.connection, "before_cursor_execute", self._record)


def _first(sql: list[str], *parts: str) -> int:
    return next(i for i, s in enumerate(sql) if all(p in s for p in parts))


# Fix 1: the upload cap is counted under the user row lock


def test_upload_counts_private_documents_under_the_user_row_lock(api, db, ana):
    with Statements(db) as seen:
        assert upload(api, ana[1], "metformin.pdf", PDF).status_code == 201
    sql = seen.sql
    lock = _first(sql, "FROM users", "FOR UPDATE")
    count = _first(sql, "count(documents.id)")
    insert = _first(sql, "INSERT INTO documents")
    assert lock < count < insert
    # The lock is held until the document row is written: nothing ends the transaction in between.
    between = sql[lock:insert]
    assert not any(s.startswith(("COMMIT", "ROLLBACK", "RELEASE SAVEPOINT")) for s in between)


# Fix 2: reopening a conversation costs a constant number of queries


def _conversation_with_steps(db, user, doc, chunk, answers: int):
    conversation = chat(db, user, "Warfarin INR", citations=[citation(1, chunk, doc)])
    for n in range(answers):
        at = NOW + timedelta(minutes=n + 1)
        db.add(Message(conversation_id=conversation.id, role="user", content=f"q{n}", created_at=at))
        db.add(
            Message(
                conversation_id=conversation.id,
                role="assistant",
                content="An answer [1].",
                outcome="clarify" if n % 2 else "answered",
                citations=[citation(1, chunk, doc)],
                metrics={
                    "steps": [
                        {"kind": "reading", "text": "Reading", "document_id": str(doc.id), "passage": 1}
                    ],
                    "options": [{"document_id": str(doc.id), "title": "stored", "page_count": 1}],
                },
                created_at=at + timedelta(seconds=1),
            )
        )
    db.flush()
    return conversation


def test_reopening_a_conversation_runs_the_same_queries_however_many_messages(api, db, ana):
    user, headers = ana
    doc = add_document(db, user, "warfarin")
    chunk = chunks_of(db, doc)[0]
    counts = []
    for answers in (2, 12):
        conversation = _conversation_with_steps(db, user, doc, chunk, answers)
        with Statements(db) as seen:
            response = api.get(f"/api/conversations/{conversation.id}", headers=headers)
        assert response.status_code == 200
        replies = [m for m in response.json()["messages"] if m["role"] == "assistant"]
        assert len(replies) == answers + 1
        # The filtering itself is unchanged: steps and options naming a visible document are kept.
        assert replies[-1]["metrics"]["steps"] == [{"kind": "reading", "text": "Reading", "passage": 1}]
        assert replies[-1]["metrics"]["options"][0]["title"] == doc.title
        counts.append(len(seen.sql))
    assert counts[0] == counts[1]


def test_reopening_drops_steps_and_options_that_name_a_hidden_document(api, db, ana, ben):
    """The batched check keeps the old filtering: another person's document never shows in steps or options."""
    user, headers = ana
    mine = add_document(db, user, "warfarin")
    theirs = add_document(db, ben[0], "metformin")
    chunk = chunks_of(db, mine)[0]
    conversation = chat(db, user, "Warfarin INR", citations=[citation(1, chunk, mine)])
    db.add(
        Message(
            conversation_id=conversation.id,
            role="user",
            content="which?",
            created_at=NOW + timedelta(minutes=1),
        )
    )
    db.add(
        Message(
            conversation_id=conversation.id,
            role="assistant",
            content="Which label do you mean?",
            outcome="clarify",
            citations=[],
            metrics={
                "steps": [
                    {"kind": "looking", "text": "Looking at metformin", "document_id": str(theirs.id)},
                    {"kind": "looking", "text": "Looking at warfarin", "document_id": str(mine.id)},
                ],
                "options": [
                    {"document_id": str(theirs.id), "title": "metformin", "page_count": 1},
                    {"document_id": str(mine.id), "title": "warfarin", "page_count": 1},
                ],
            },
            created_at=NOW + timedelta(minutes=1, seconds=1),
        )
    )
    db.flush()
    body = api.get(f"/api/conversations/{conversation.id}", headers=headers).json()
    reply = body["messages"][-1]
    assert [o["document_id"] for o in reply["metrics"]["options"]] == [str(mine.id)]
    assert all("metformin" not in s["text"] for s in reply["metrics"]["steps"])
    assert str(theirs.id) not in str(body)


# Fix 3: the shared per person read allowance


def _read_routes(db, user):
    doc = add_document(db, user, "warfarin")
    conversation = chat(db, user, "Warfarin INR")
    return [
        ("/api/conversations", {}),
        ("/api/conversations", {"q": "warfarin"}),
        (f"/api/conversations/{conversation.id}", {}),
        (f"/api/documents/{doc.id}", {}),
        ("/api/library/catalogue", {}),
    ]


@pytest.mark.parametrize("which", range(5))
def test_each_read_route_answers_429_past_the_shared_allowance(api, db, ana, ben, which):
    api.app.state.reads_throttle = SlidingWindow(2, 60)
    path, params = _read_routes(db, ana[0])[which]
    for _ in range(2):
        assert api.get(path, headers=ana[1], params=params).status_code == 200
    refused = api.get(path, headers=ana[1], params=params)
    assert (refused.status_code, refused.json()["error"]) == (429, TOO_MANY)
    # Per person: Ben still has his own allowance.
    assert api.get("/api/library/catalogue", headers=ben[1]).status_code == 200


def test_the_read_allowance_is_shared_and_checked_before_the_lookup(api, db, ana):
    api.app.state.reads_throttle = SlidingWindow(3, 60)
    routes = _read_routes(db, ana[0])
    for path, params in routes[:3]:
        assert api.get(path, headers=ana[1], params=params).status_code == 200
    # A missing id is refused by the limit, not answered 404, so ids cannot be probed past it.
    missing = api.get(f"/api/documents/{uuid.uuid4()}", headers=ana[1])
    assert missing.status_code == 429


def test_the_two_second_document_list_poll_keeps_its_own_allowance(api, db, ana):
    api.app.state.reads_throttle = SlidingWindow(1, 60)
    assert api.get("/api/library/catalogue", headers=ana[1]).status_code == 200
    assert api.get("/api/library/catalogue", headers=ana[1]).status_code == 429
    # Reads are spent; the library's poll of GET /api/documents is unaffected (30 polls is one minute).
    for _ in range(30):
        assert api.get("/api/documents", headers=ana[1]).status_code == 200
    # And polling never spends the reads allowance.
    api.app.state.reads_throttle = SlidingWindow(1, 60)
    for _ in range(5):
        api.get("/api/documents", headers=ana[1])
    assert api.get("/api/library/catalogue", headers=ana[1]).status_code == 200


# Fix 5: admins get the missing route 404 on user routes, before any validation


def _shape(response) -> tuple[int, dict]:
    body = response.json()
    body.pop("request_id", None)
    return response.status_code, body


def test_malformed_user_route_requests_from_an_admin_answer_like_a_missing_route(api, db, ada):
    headers = ada[1]
    # A path the router itself answers (allowed on the admin host, no route matches), not the new branch.
    missing = _shape(api.get("/api/admin/no-such-route", headers=headers))
    assert missing == (404, {"error": "Not Found"})
    probes = [
        api.get("/api/documents/not-a-uuid", headers=headers),
        api.post("/api/documents", headers=headers),
        api.get("/api/search", headers=headers),
        api.post("/api/chat", headers=headers, json={}),
        api.get("/api/conversations", headers=headers, params={"limit": "x"}),
        api.post("/api/library/not-a-uuid", headers=headers),
        api.get("/api/library/catalogue", headers=headers),
    ]
    assert [_shape(r) for r in probes] == [missing] * len(probes)


def test_the_admin_host_still_reaches_me_and_the_admin_api(api, db, ada):
    assert api.get("/api/me", headers=ada[1]).status_code == 200
    # Validation still runs on admin routes: a missing file is 422, not the missing route 404.
    assert upload(api, ada[1], "a.pdf", PDF, path="/api/admin/documents").status_code == 201
    assert api.post("/api/admin/documents", headers=ada[1]).status_code == 422


def test_user_accounts_still_get_validation_errors_on_the_app_host(api, db, ana):
    assert api.get("/api/documents/not-a-uuid", headers=ana[1]).status_code == 422
