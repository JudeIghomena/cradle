"""PR 7: history (list, read, delete), search and retention. Real Postgres; the embedder is the fake."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from cradle.chat.quota import midnight_utc, questions_today
from cradle.conversations import retention
from cradle.conversations.history import Cursor, like_pattern
from cradle.core.db import get_engine
from cradle.core.throttle import SlidingWindow
from cradle.embeddings.client import get_embedder
from cradle.models import Chunk, Conversation, Document, Message
from cradle.storage import MemoryStore, get_store
from tests.conftest import make_app
from tests.fakes import FakeEmbedder
from tests.test_documents import account
from tests.test_retrieval import add_document

NOW = datetime.now(UTC)


class CountingEmbedder(FakeEmbedder):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def embed_query(self, text: str) -> list[float]:
        self.calls += 1
        return super().embed_query(text)


class Api:
    def __init__(self, db):
        self.embedder: CountingEmbedder | None = CountingEmbedder()
        self.app = make_app(db)
        self.app.dependency_overrides[get_embedder] = lambda: self.embedder
        self.client = TestClient(self.app)

    def get(self, path, headers, **params):
        return self.client.get(path, headers=headers, params=params)

    def delete(self, path, headers, body=None):
        return self.client.request("DELETE", path, headers=headers, json=body)


@pytest.fixture
def api(db):
    return Api(db)


@pytest.fixture
def ana(db, settings):
    return account(db, settings)


@pytest.fixture
def ben(db, settings):
    return account(db, settings)


def citation(number: int, chunk: Chunk, doc: Document) -> dict:
    return {
        "number": number,
        "chunk_id": str(chunk.id),
        "document_id": str(doc.id),
        "document_title": doc.title,
        "section": chunk.section or "",
        "page_start": chunk.page_start,
        "page_end": chunk.page_end,
    }


def chat(
    db,
    user,
    title: str,
    *,
    at: datetime = NOW,
    outcome: str | None = "answered",
    question: str | None = None,
    answer: str = "An answer [1].",
    citations: list | None = None,
    started: datetime | None = None,
) -> Conversation:
    """One stored turn, with explicit times (every row in a test transaction would otherwise share now())."""
    conversation = Conversation(user_id=user.id, title=title, created_at=started or at - timedelta(seconds=2))
    db.add(conversation)
    db.flush()
    db.add(
        Message(
            conversation_id=conversation.id,
            role="user",
            content=question or title,
            created_at=at - timedelta(seconds=1),
        )
    )
    if outcome is not None:
        db.add(
            Message(
                conversation_id=conversation.id,
                role="assistant",
                content=answer,
                outcome=outcome,
                citations=citations or [],
                metrics={"latency_ms": 10},
                created_at=at,
            )
        )
    db.flush()
    return conversation


def chunks_of(db, doc: Document) -> list[Chunk]:
    return list(
        db.execute(select(Chunk).where(Chunk.document_id == doc.id).order_by(Chunk.ordinal)).scalars()
    )


def ids(response) -> list[str]:
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


# Listing


def test_history_lists_the_callers_conversations_newest_first_with_badges(api, db, ana):
    user, headers = ana
    doc = add_document(db, user, "warfarin")
    chunk = chunks_of(db, doc)[0]
    cited = chat(db, user, "Warfarin INR", at=NOW - timedelta(hours=1), citations=[citation(1, chunk, doc)])
    refused = chat(db, user, "Mona Lisa", at=NOW - timedelta(hours=2), outcome="refused")
    unanswered = chat(db, user, "Still running", at=NOW - timedelta(hours=3), outcome=None)

    body = api.get("/api/conversations", headers).json()
    assert [i["id"] for i in body["items"]] == [str(cited.id), str(refused.id), str(unanswered.id)]
    first = body["items"][0]
    assert first["title"] == "Warfarin INR" and first["questions"] == 1 and first["outcome"] == "cited"
    assert first["first_question"] == "Warfarin INR" and first["documents"] == ["Warfarin"]
    assert datetime.fromisoformat(first["last_at"]) == NOW - timedelta(hours=1)
    assert body["items"][1]["outcome"] == "refused" and body["items"][1]["documents"] == []
    assert body["items"][2]["outcome"] is None
    assert body["next_cursor"] is None and body["total_30_days"] == 3


def test_history_never_lists_another_persons_conversations(api, db, ana, ben):
    chat(db, ana[0], "Ana's question")
    assert ids(api.get("/api/conversations", ben[1])) == []
    assert api.get("/api/conversations", ben[1]).json()["total_30_days"] == 0


def test_history_pages_with_a_cursor_without_skipping_ties(api, db, ana):
    user, headers = ana
    tie = NOW - timedelta(seconds=90)
    made = [chat(db, user, f"Q{n}", at=tie if n in (1, 2) else NOW - timedelta(minutes=n)) for n in range(5)]
    expected = [str(c.id) for c in made[:1]]
    expected += sorted([str(made[1].id), str(made[2].id)], reverse=True)
    expected += [str(c.id) for c in made[3:]]

    seen: list[str] = []
    cursor = None
    for _ in range(5):
        params = {"limit": 2} | ({"before": cursor} if cursor else {})
        body = api.get("/api/conversations", headers, **params).json()
        seen += [item["id"] for item in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert seen == expected


@pytest.mark.parametrize("before", ["not-a-cursor", Cursor(NOW, uuid.uuid4()).encode()[:-6], "%%%"])
def test_a_broken_cursor_is_refused(api, ana, before):
    assert api.get("/api/conversations", ana[1], before=before).status_code == 422


def test_a_cursor_round_trips():
    cursor = Cursor(NOW, uuid.uuid4())
    assert Cursor.decode(cursor.encode()) == cursor


@pytest.mark.parametrize("params", [{"limit": 51}, {"limit": 0}, {"filter": "flagged"}, {"q": "x" * 201}])
def test_bad_list_parameters_are_refused(api, ana, params):
    assert api.get("/api/conversations", ana[1], **params).status_code == 422


def test_q_matches_titles_and_message_text_case_insensitively(api, db, ana):
    user, headers = ana
    by_title = chat(db, user, "Warfarin and vitamin K")
    by_answer = chat(db, user, "Something else", answer="Avoid large changes in VITAMIN k intake [1].")
    chat(db, user, "Metformin dose")
    assert set(ids(api.get("/api/conversations", headers, q="vitamin k"))) == {
        str(by_title.id),
        str(by_answer.id),
    }


@pytest.mark.parametrize(("q", "title"), [("%", "100% sure"), ("_", "snake_case"), ("\\", "back\\slash")])
def test_wildcards_in_q_match_only_themselves(api, db, ana, q, title):
    user, headers = ana
    literal = chat(db, user, title)
    chat(db, user, "plain words")
    assert ids(api.get("/api/conversations", headers, q=q)) == [str(literal.id)]


def test_like_pattern_escapes_the_escape_character_first():
    assert like_pattern("a\\%_b") == "%a\\\\\\%\\_b%"


def test_the_filter_maps_to_the_badge(api, db, ana):
    user, headers = ana
    cited = chat(db, user, "cited", at=NOW - timedelta(minutes=1))
    refused = chat(db, user, "refused", outcome="refused", at=NOW - timedelta(minutes=2))
    flagged = chat(db, user, "flagged", outcome="flagged", at=NOW - timedelta(minutes=3))
    # Answered later in the same conversation after a refusal: the badge, and so the filter, says cited.
    mixed = chat(db, user, "mixed", outcome="refused", at=NOW - timedelta(minutes=4))
    db.add(
        Message(
            conversation_id=mixed.id,
            role="assistant",
            content="ok [1]",
            outcome="answered",
            created_at=NOW - timedelta(minutes=4) + timedelta(seconds=1),
        )
    )
    db.flush()
    assert ids(api.get("/api/conversations", headers, filter="cited")) == [str(cited.id), str(mixed.id)]
    assert ids(api.get("/api/conversations", headers, filter="refused")) == [str(refused.id)]
    assert len(ids(api.get("/api/conversations", headers, filter="all"))) == 4
    assert str(flagged.id) in ids(api.get("/api/conversations", headers))


def test_listed_document_titles_are_read_again_through_the_visibility_rule(api, db, ana, settings):
    user, headers = ana
    owner, _ = account(db, settings, kind="admin", email="ops-ada@cradlenest.app")
    shared = add_document(db, owner, "metformin", visibility="shared", readers=[user])
    own = add_document(db, user, "warfarin")
    chat(
        db,
        user,
        "both",
        citations=[citation(1, chunks_of(db, shared)[0], shared), citation(2, chunks_of(db, own)[0], own)],
    )
    assert api.get("/api/conversations", headers).json()["items"][0]["documents"] == ["Metformin", "Warfarin"]
    api.app.dependency_overrides[get_store] = MemoryStore
    assert api.delete(f"/api/documents/{shared.id}", headers).status_code == 204  # out of the library
    db.delete(own)
    db.flush()
    assert api.get("/api/conversations", headers).json()["items"][0]["documents"] == []


def test_total_30_days_ignores_q_and_filter_and_older_conversations(api, db, ana):
    user, headers = ana
    chat(db, user, "recent", outcome="refused")
    chat(db, user, "old", at=NOW - timedelta(days=31))
    body = api.get("/api/conversations", headers, q="recent", filter="cited").json()
    assert body["items"] == [] and body["total_30_days"] == 1


# Reading one


def test_a_conversation_reads_back_in_order_with_its_cited_passages(api, db, ana):
    user, headers = ana
    doc = add_document(db, user, "warfarin")
    first, second = chunks_of(db, doc)[:2]
    conversation = chat(db, user, "INR", citations=[citation(1, first, doc), citation(2, second, doc)])
    db.add(
        Message(
            conversation_id=conversation.id,
            role="user",
            content="And pregnancy?",
            created_at=NOW + timedelta(seconds=1),
        )
    )
    follow = Message(
        conversation_id=conversation.id,
        role="assistant",
        content="Avoid [1].",
        outcome="answered",
        citations=[citation(1, second, doc)],
        created_at=NOW + timedelta(seconds=2),
    )
    db.add(follow)
    db.flush()

    body = api.get(f"/api/conversations/{conversation.id}", headers).json()
    assert body["id"] == str(conversation.id) and body["title"] == "INR"
    assert [(m["role"], m["content"]) for m in body["messages"]] == [
        ("user", "INR"),
        ("assistant", "An answer [1]."),
        ("user", "And pregnancy?"),
        ("assistant", "Avoid [1]."),
    ]
    answer = body["messages"][1]
    assert answer["outcome"] == "answered" and answer["metrics"] == {"latency_ms": 10}
    assert [c["number"] for c in answer["citations"]] == [1, 2]
    passages = body["passages"]
    assert [(p["message_id"], p["number"]) for p in passages] == [
        (answer["id"], 1),
        (answer["id"], 2),
        (str(follow.id), 1),
    ]
    assert (
        passages[0]["document_title"] == "Warfarin"
        and passages[0]["text"] == first.text[: len(passages[0]["text"])]
    )
    assert passages[0]["chunk_id"] == str(first.id)
    assert set(passages[0]) >= {"document_id", "section", "page_start", "page_end", "excerpt", "text", "chip"}


def test_passages_from_a_deleted_or_unshared_document_drop_out(api, db, ana, settings):
    user, headers = ana
    owner, _ = account(db, settings, kind="admin", email="ops-ada@cradlenest.app")
    shared = add_document(db, owner, "metformin", visibility="shared", readers=[user])
    own = add_document(db, user, "warfarin")
    keep = add_document(db, user, "atorvastatin")
    conversation = chat(
        db,
        user,
        "three",
        citations=[
            citation(1, chunks_of(db, shared)[0], shared),
            citation(2, chunks_of(db, own)[0], own),
            citation(3, chunks_of(db, keep)[0], keep),
        ],
    )
    before = api.get(f"/api/conversations/{conversation.id}", headers).json()
    assert [p["number"] for p in before["passages"]] == [1, 2, 3]  # all visible before the removals
    shared.visibility = "private"
    db.delete(own)
    db.flush()
    body = api.get(f"/api/conversations/{conversation.id}", headers).json()
    assert [p["number"] for p in body["passages"]] == [3]
    assert [c["number"] for c in body["messages"][1]["citations"]] == [3]  # no title of a hidden document


def test_a_malformed_stored_citation_is_skipped_not_a_server_error(api, db, ana):
    user, headers = ana
    conversation = chat(db, user, "odd", citations=[{"number": 1, "chunk_id": "nope"}, "junk"])
    response = api.get(f"/api/conversations/{conversation.id}", headers)
    assert response.status_code == 200 and response.json()["passages"] == []


def test_another_persons_conversation_reads_as_not_found(api, db, ana, ben):
    conversation = chat(db, ana[0], "Ana's")
    for path in (f"/api/conversations/{conversation.id}", f"/api/conversations/{uuid.uuid4()}"):
        response = api.get(path, ben[1])
        assert response.status_code == 404 and response.json()["error"] == "Conversation not found."


# Deleting


def test_deleting_a_conversation_removes_it_and_its_messages(api, db, ana):
    user, headers = ana
    conversation = chat(db, user, "gone")
    response = api.delete(f"/api/conversations/{conversation.id}", headers)
    assert response.status_code == 204 and response.content == b""
    db.expire_all()
    assert db.get(Conversation, conversation.id) is None
    assert db.execute(select(Message).where(Message.conversation_id == conversation.id)).first() is None
    assert api.delete(f"/api/conversations/{conversation.id}", headers).status_code == 404


def test_nobody_can_delete_another_persons_conversation(api, db, ana, ben):
    conversation = chat(db, ana[0], "Ana's")
    assert api.delete(f"/api/conversations/{conversation.id}", ben[1]).status_code == 404
    db.expire_all()
    assert db.get(Conversation, conversation.id) is not None


def test_delete_all_removes_only_the_callers_conversations(api, db, ana, ben):
    mine = [chat(db, ana[0], "one"), chat(db, ana[0], "two")]
    theirs = chat(db, ben[0], "Ben's")
    response = api.delete("/api/conversations", ana[1], {"confirm": "delete all"})
    assert response.status_code == 204
    db.expire_all()
    assert all(db.get(Conversation, c.id) is None for c in mine)
    assert db.get(Conversation, theirs.id) is not None


@pytest.mark.parametrize("body", [None, {}, {"confirm": "yes"}, {"confirm": "DELETE ALL"}])
def test_delete_all_needs_the_exact_confirmation(api, db, ana, body):
    conversation = chat(db, ana[0], "kept")
    assert api.delete("/api/conversations", ana[1], body).status_code == 422
    db.expire_all()
    assert db.get(Conversation, conversation.id) is not None


@pytest.mark.parametrize("delete_all", [True, False])
def test_deleting_history_does_not_hand_back_todays_questions(api, db, ana, delete_all):
    user, headers = ana
    now = max(datetime.now(UTC), midnight_utc() + timedelta(seconds=5))  # never straddles midnight
    today = chat(db, user, "today", at=now)
    chat(db, user, "today again", at=now)
    yesterday = chat(db, user, "yesterday", at=NOW - timedelta(days=2))
    before = questions_today(db, user.id)
    assert before == 2
    if delete_all:
        assert api.delete("/api/conversations", headers, {"confirm": "delete all"}).status_code == 204
    else:
        assert api.delete(f"/api/conversations/{today.id}", headers).status_code == 204
        assert api.delete(f"/api/conversations/{yesterday.id}", headers).status_code == 204
    assert questions_today(db, user.id) == before


def test_the_chat_cap_still_refuses_after_history_is_deleted(api, db, ana):
    from tests.test_chat import Rig

    user, headers = ana
    add_document(db, user, "warfarin")
    user.daily_question_limit = 1
    db.flush()
    rig = Rig(db)
    assert rig.ask(headers).status_code == 200
    assert api.delete("/api/conversations", headers, {"confirm": "delete all"}).status_code == 204
    again = rig.ask(headers)
    assert again.status_code == 429 and again.json()["code"] == "daily_limit"


# Admin accounts


def test_admin_accounts_have_no_history_or_search(api, db, settings):
    admin, headers = account(db, settings, kind="admin", email="ops-ada@cradlenest.app")
    conversation = chat(db, admin, "should not exist")
    assert api.get("/api/conversations", headers).status_code == 404
    assert api.get(f"/api/conversations/{conversation.id}", headers).status_code == 404
    assert api.delete(f"/api/conversations/{conversation.id}", headers).status_code == 404
    assert api.delete("/api/conversations", headers, {"confirm": "delete all"}).status_code == 404
    assert api.get("/api/search", headers, q="warfarin").status_code == 404
    db.expire_all()
    assert db.get(Conversation, conversation.id) is not None


# Search


def test_search_finds_passages_grouped_by_document_and_matching_conversations(api, db, ana):
    user, headers = ana
    add_document(db, user, "warfarin")
    add_document(db, user, "metformin")
    talk = chat(db, user, "Warfarin and INR")
    chat(db, user, "Metformin dose")

    body = api.get("/api/search", headers, q="warfarin").json()
    assert body["q"] == "warfarin" and body["kind"] == "all" and body["documents"] == 2
    assert body["passages"] and body["passages"][0]["document_title"] == "Warfarin"
    numbers = [p["number"] for g in body["passages"] for p in g["passages"]]
    assert numbers == list(range(1, body["passage_count"] + 1)) and body["passage_count"] <= 10
    assert len({g["document_id"] for g in body["passages"]}) == len(body["passages"])
    assert set(body["passages"][0]["passages"][0]) >= {"excerpt", "text", "chip", "section", "page_start"}
    assert [c["id"] for c in body["conversations"]] == [str(talk.id)]
    assert api.embedder.calls == 1


def test_search_kinds_skip_the_work_they_do_not_show(api, db, ana):
    user, headers = ana
    add_document(db, user, "warfarin")
    chat(db, user, "Warfarin and INR")
    only_talk = api.get("/api/search", headers, q="warfarin", kind="conversations").json()
    assert only_talk["passages"] == [] and len(only_talk["conversations"]) == 1
    assert api.embedder.calls == 0
    only_passages = api.get("/api/search", headers, q="warfarin", kind="passages").json()
    assert only_passages["passages"] and only_passages["conversations"] == []
    assert api.embedder.calls == 1


def test_an_unrelated_search_returns_no_passages(api, db, ana):
    user, headers = ana
    add_document(db, user, "warfarin")
    body = api.get("/api/search", headers, q="Mona Lisa painting").json()
    assert body["passages"] == [] and body["passage_count"] == 0


def test_search_never_shows_another_persons_conversations_or_private_documents(api, db, ana, ben):
    add_document(db, ana[0], "warfarin")
    chat(db, ana[0], "Warfarin and INR")
    body = api.get("/api/search", ben[1], q="warfarin").json()
    assert body["conversations"] == [] and body["passages"] == [] and body["documents"] == 0


@pytest.mark.parametrize("q", ["a", "x" * 201, "\x00\x00", "  a  "])
def test_search_needs_two_to_two_hundred_characters(api, ana, q):
    assert api.get("/api/search", ana[1], q=q).status_code == 422


def test_search_has_its_own_per_minute_limit(api, db, ana, ben):
    api.app.state.search_throttle = SlidingWindow(2, 60)
    for _ in range(2):
        assert api.get("/api/search", ana[1], q="warfarin").status_code == 200
    third = api.get("/api/search", ana[1], q="warfarin")
    assert third.status_code == 429 and third.json()["code"] == "rate_limited"
    assert third.json()["error"] == "Too many searches in a minute. Wait a moment, then search again."
    assert api.get("/api/search", ben[1], q="warfarin").status_code == 200


def test_search_without_an_embedder_is_a_clear_503_but_conversations_still_work(api, db, ana):
    api.embedder = None
    chat(db, ana[0], "Warfarin and INR")
    response = api.get("/api/search", ana[1], q="warfarin")
    assert response.status_code == 503 and response.json()["code"] == "not_configured"
    assert api.get("/api/search", ana[1], q="warfarin", kind="conversations").status_code == 200


def test_a_failing_embedder_is_a_clean_error(api, db, ana):
    class Broken(CountingEmbedder):
        def embed_query(self, text: str) -> list[float]:
            raise RuntimeError("provider down: secret detail")

    api.embedder = Broken()
    response = api.get("/api/search", ana[1], q="warfarin")
    assert response.status_code == 502 and "secret" not in response.text


def test_no_database_connection_is_held_during_the_embedding_call(api, db, ana):
    seen = []

    class Watching(CountingEmbedder):
        def embed_query(self, text: str) -> list[float]:
            seen.append(db.in_transaction())
            return super().embed_query(text)

    api.embedder = Watching()
    assert api.get("/api/search", ana[1], q="warfarin").status_code == 200
    assert seen == [False]


def test_search_does_not_count_against_daily_questions(api, db, ana):
    api.get("/api/search", ana[1], q="warfarin")
    assert questions_today(db, ana[0].id) == 0


# Retention


def test_retention_deletes_only_conversations_quiet_for_longer_than_the_window(db, ana, ben):
    old = chat(db, ana[0], "old", at=NOW - timedelta(days=31))
    old_ben = chat(db, ben[0], "old too", at=NOW - timedelta(days=40))
    recent = chat(db, ana[0], "recent", at=NOW - timedelta(days=29))
    revived = chat(db, ana[0], "revived", at=NOW - timedelta(days=1), started=NOW - timedelta(days=60))
    deleted = retention.delete_expired(db, NOW, days=30)
    assert deleted == 2
    db.expire_all()
    assert db.get(Conversation, old.id) is None and db.get(Conversation, old_ben.id) is None
    assert db.get(Conversation, recent.id) is not None and db.get(Conversation, revived.id) is not None
    assert db.execute(select(Message).where(Message.conversation_id == old.id)).first() is None


def test_retention_uses_the_setting_by_default(db, ana, settings):
    chat(db, ana[0], "old", at=NOW - timedelta(days=settings.conversation_retention_days + 1))
    chat(db, ana[0], "recent", at=NOW - timedelta(days=settings.conversation_retention_days - 1))
    assert retention.delete_expired(db, NOW) == 1


def test_retention_works_in_bounded_batches(db, ana, monkeypatch):
    monkeypatch.setattr(retention, "BATCH", 2)
    for n in range(5):
        chat(db, ana[0], f"old {n}", at=NOW - timedelta(days=31))
    assert retention.delete_expired(db, NOW, days=30) == 5


def test_retention_skips_while_another_replica_holds_the_lock_and_unlocks_after(database):
    with database.connect() as other:
        assert other.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": retention.LOCK_KEY}).scalar()
        try:
            assert retention.run_once(get_engine()) is None
        finally:
            other.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": retention.LOCK_KEY})
            other.commit()
    assert retention.run_once(get_engine()) == 0
    with database.connect() as after:  # released: anyone can take it again
        assert after.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": retention.LOCK_KEY}).scalar()
        after.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": retention.LOCK_KEY})
        after.commit()


def test_the_retention_job_never_starts_in_tests(db, monkeypatch):
    started = []
    monkeypatch.setattr(retention, "retention_loop", lambda engine: started.append(engine))
    with TestClient(make_app(db)):
        pass
    assert started == []


def test_each_reply_follows_its_own_question_when_two_questions_overlap():
    from datetime import UTC, datetime, timedelta

    from cradle.conversations.history import paired
    from cradle.models import Message

    start = datetime(2026, 12, 12, tzinfo=UTC)

    def msg(role, request_id, seconds):
        return Message(
            id=uuid.uuid4(),
            role=role,
            request_id=request_id,
            content=role + (request_id or ""),
            created_at=start + timedelta(seconds=seconds),
        )

    q1, q2, a2, a1 = (
        msg("user", "r1", 0),
        msg("user", "r2", 1),
        msg("assistant", "r2", 2),
        msg("assistant", "r1", 3),
    )
    assert [m.content for m in paired([q1, q2, a2, a1])] == ["userr1", "assistantr1", "userr2", "assistantr2"]
    orphan = msg("assistant", None, 4)
    assert paired([q1, orphan])[-1] is orphan


def test_the_conversation_view_puts_each_reply_after_its_own_question(api, db, ana):
    user, headers = ana
    conversation = Conversation(user_id=user.id, title="overlap", created_at=NOW - timedelta(seconds=10))
    db.add(conversation)
    db.flush()
    rows = [
        ("user", "first", "r1", 0),
        ("user", "second", "r2", 1),
        ("assistant", "reply two", "r2", 2),
        ("assistant", "reply one", "r1", 3),
    ]
    for role, content, request_id, seconds in rows:
        db.add(
            Message(
                conversation_id=conversation.id,
                role=role,
                content=content,
                request_id=request_id,
                outcome="answered" if role == "assistant" else None,
                created_at=NOW - timedelta(seconds=9 - seconds),
            )
        )
    db.flush()
    body = api.get(f"/api/conversations/{conversation.id}", headers).json()
    assert [m["content"] for m in body["messages"]] == ["first", "reply one", "second", "reply two"]


def test_retention_drops_deleted_question_tallies_from_before_today(db, ana):
    from datetime import date

    from cradle.conversations.retention import delete_expired
    from cradle.models import DeletedQuestions

    user, _ = ana
    today = NOW.astimezone(UTC).date()
    db.add_all(
        [
            DeletedQuestions(user_id=user.id, day=date.fromordinal(today.toordinal() - 1), count=3),
            DeletedQuestions(user_id=user.id, day=today, count=2),
        ]
    )
    db.flush()
    delete_expired(db, NOW)
    assert [r.day for r in db.query(DeletedQuestions).filter_by(user_id=user.id)] == [today]
