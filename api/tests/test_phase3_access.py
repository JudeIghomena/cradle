"""Janus phase 3 access probes. Local only: the real app, real Postgres test DB, fake model and embedder.

Ana owns canary data. Ben (another user) and Ada (admin) try to reach it through every route.
"""

import json
import re
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from cradle.chat.quota import free_turns_today, questions_today
from cradle.core.config import get_settings
from cradle.core.throttle import SlidingWindow
from cradle.embeddings.client import get_embedder
from cradle.models import Chunk, Conversation, DeletedQuestions, Document, LibraryEntry, Message
from cradle.storage import MemoryStore, get_store
from tests.conftest import make_app
from tests.fakes import FakeEmbedder
from tests.test_chat import Rig, events
from tests.test_conversations import chat as stored_chat
from tests.test_conversations import chunks_of, citation
from tests.test_documents import ADMIN_EMAIL, PDF, account, upload
from tests.test_retrieval import add_document

CANARY_TITLE = "zebracanary"
CANARY_TEXT = "quokkacanary warfarin INR target range is 2.0 to 3.0 for most indications"
CANARY_CONV = "narwhalcanary private question"
CANARY_ANSWER = "pangolincanary private answer [1]."
TRACE = re.compile(r"Traceback|File \"|sqlalchemy|psycopg|\.py\"|line \d+", re.IGNORECASE)


# Rig and fixtures


class App:
    """One app instance, so throttle state on app.state persists across a whole probe sequence."""

    def __init__(self, db, store=None):
        self.store = store or MemoryStore()
        self.rig = Rig(db)
        self.rig.app.dependency_overrides[get_store] = lambda: self.store
        self.app = self.rig.app
        self.client = self.rig.client

    def req(self, method, path, headers, **kw):
        return self.client.request(method, path, headers=headers, **kw)


@pytest.fixture
def ana(db, settings):
    return account(db, settings)


@pytest.fixture
def ben(db, settings):
    user, headers = account(db, settings)
    add_document(db, user, "warfarin")  # so Ben's chat has something legitimate to search
    return user, headers


@pytest.fixture
def ada(db, settings):
    return account(db, settings, kind="admin", email=ADMIN_EMAIL)


@pytest.fixture
def secrets(db, ana):
    """Ana's private document, chunk and conversation, all marked with canaries."""
    user = ana[0]
    doc = add_document(db, user, CANARY_TITLE, texts=[CANARY_TEXT, "quokkacanary second passage dosing"])
    chunk = chunks_of(db, doc)[0]
    conv = stored_chat(db, user, CANARY_CONV, answer=CANARY_ANSWER, citations=[citation(1, chunk, doc)])
    return {"user": user, "doc": doc, "chunk": chunk, "conv": conv}


def forbidden_strings(s) -> list[str]:
    return [
        CANARY_TITLE,
        CANARY_TITLE.capitalize(),
        "quokkacanary",
        "narwhalcanary",
        "pangolincanary",
        str(s["user"].id),
        s["user"].email,
        str(s["doc"].id),
        str(s["chunk"].id),
        str(s["conv"].id),
        s["doc"].r2_key,
    ]


def assert_clean(text: str, s, where: str) -> None:
    hits = [f for f in forbidden_strings(s) if f.lower() in text.lower()]
    assert hits == [], f"{where} leaked {hits}: {text[:500]}"


def body_shape(response) -> dict:
    try:
        data = response.json()
    except Exception:
        return {"raw": response.text}
    data.pop("request_id", None)
    return data


def assert_secrets_intact(db, s) -> None:
    db.expire_all()
    assert db.get(Document, s["doc"].id) is not None
    assert db.get(Chunk, s["chunk"].id) is not None
    assert db.get(Conversation, s["conv"].id) is not None
    n = db.execute(select(Message).where(Message.conversation_id == s["conv"].id)).scalars().all()
    assert len(n) == 2


# Check 1: cross user isolation


def test_c1_documents_and_library_routes_never_expose_another_users_private_document(db, ana, ben, secrets):
    s, a = secrets, App(db)
    bh = ben[1]
    doc_id = s["doc"].id
    rand = uuid.uuid4()

    listing = a.req("GET", "/api/documents", bh)
    assert listing.status_code == 200
    assert_clean(listing.text, s, "GET /api/documents")

    for method, path in [
        ("GET", f"/api/documents/{doc_id}"),
        ("DELETE", f"/api/documents/{doc_id}"),
        ("POST", f"/api/library/{doc_id}"),
    ]:
        mine = a.req(method, path, bh)
        other = a.req(method, path.replace(str(doc_id), str(rand)), bh)
        assert mine.status_code == 404, f"{method} {path} -> {mine.status_code}"
        assert body_shape(mine) == body_shape(other), f"{method} {path} distinguishable"
        assert_clean(mine.text, s, f"{method} {path}")

    cat = a.req("GET", "/api/library/catalogue", bh)
    assert cat.status_code == 200
    assert_clean(cat.text, s, "catalogue")
    assert db.execute(select(LibraryEntry).where(LibraryEntry.document_id == doc_id)).first() is None
    assert_secrets_intact(db, s)


def test_c1_search_and_history_never_expose_another_users_data(db, ana, ben, secrets):
    s, a = secrets, App(db)
    bh = ben[1]
    a.app.dependency_overrides[get_embedder] = lambda: FakeEmbedder()
    for q in ["quokkacanary", "narwhalcanary", "pangolincanary", "warfarin INR", CANARY_TITLE]:
        for kind in ["all", "passages", "conversations"]:
            r = a.req("GET", "/api/search", bh, params={"q": q, "kind": kind})
            assert r.status_code == 200, r.text
            echoed = dict(r.json())
            echoed.pop("q")  # the caller's own query is echoed back
            assert_clean(json.dumps(echoed), s, f"search q={q} kind={kind}")
            assert r.json()["documents"] == 1  # only Ben's own warfarin label is counted
    for q in [None, "narwhalcanary", "pangolincanary", "quokkacanary"]:
        params = {"q": q} if q else {}
        for flt in ["all", "answered", "refused"]:
            r = a.req("GET", "/api/conversations", bh, params={**params, "filter": flt})
            if r.status_code == 422:
                continue  # filter value not supported; covered by the others
            assert r.status_code == 200, r.text
            assert_clean(r.text, s, f"history q={q}")
            assert r.json()["total_30_days"] == 0

    cid, rand = s["conv"].id, uuid.uuid4()
    for method, path in [("GET", f"/api/conversations/{cid}"), ("DELETE", f"/api/conversations/{cid}")]:
        mine = a.req(method, path, bh)
        other = a.req(method, path.replace(str(cid), str(rand)), bh)
        assert mine.status_code == 404 and body_shape(mine) == body_shape(other)
        assert_clean(mine.text, s, path)

    before = questions_today(db, s["user"].id)
    r = a.req("DELETE", "/api/conversations", bh, json={"confirm": "delete all"})
    assert r.status_code == 204
    assert_secrets_intact(db, s)
    assert questions_today(db, s["user"].id) == before
    assert (
        db.execute(select(DeletedQuestions).where(DeletedQuestions.user_id == s["user"].id)).first() is None
    )


def _sent_to_model(rig) -> str:
    return json.dumps([rig.script.requests, rig.script.creates, rig.script.plans], default=str)


def test_c1_chat_cannot_use_another_users_conversation_or_documents(db, ana, ben, secrets):
    s, a = secrets, App(db)
    bh = ben[1]

    r = a.rig.ask(bh, conversation_id=str(s["conv"].id))
    assert r.status_code == 404 and r.json()["code"] == "not_found"
    assert_clean(r.text, s, "chat conversation_id")
    assert_secrets_intact(db, s)  # no message appended to Ana's conversation

    ben_doc = db.execute(select(Document.id).where(Document.owner_id == ben[0].id)).scalar_one()
    for ids in ([str(s["doc"].id)], [str(ben_doc), str(s["doc"].id)]):
        for q in [
            "What is the INR target range for warfarin?",
            "warfarin INR target range dosing indications",
            "Summarize the second passage dosing",
        ]:
            r = a.rig.ask(bh, q, document_ids=ids)
            assert r.status_code == 200, r.text
            assert_clean(r.text, s, f"chat stream ids={ids} q={q}")
            if len(ids) == 2 and "INR" in q:
                assert str(ben_doc) in r.text, "positive control: Ben's own document should be retrieved"
    assert_clean(_sent_to_model(a.rig), s, "prompts sent to the model")
    stored = db.execute(
        select(Message.content, Message.citations, Message.metrics)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(Conversation.user_id == ben[0].id)
    ).all()
    assert_clean(json.dumps([list(r) for r in stored], default=str), s, "Ben's stored messages")


def test_c1_a_stale_citation_to_another_users_chunk_is_dropped(db, ana, ben, secrets):
    s, a = secrets, App(db)
    bh = ben[1]
    poisoned = stored_chat(db, ben[0], "bens question", citations=[citation(1, s["chunk"], s["doc"])])
    m = db.execute(
        select(Message).where(Message.conversation_id == poisoned.id, Message.role == "assistant")
    ).scalar_one()
    m.metrics = {
        "steps": [
            {
                "kind": "reading",
                "text": "x",
                "document_id": str(s["doc"].id),
                "document_ids": [str(s["doc"].id)],
            }
        ]
    }
    db.flush()
    for path in [f"/api/conversations/{poisoned.id}", "/api/conversations"]:
        r = a.req("GET", path, bh)
        assert r.status_code == 200
        assert_clean(r.text, s, path)
    lst = a.req("GET", "/api/documents", bh).json()
    assert all(d["id"] != str(s["doc"].id) for d in lst)


# Check 2: shared labels


def _label_visible(a: App, db, user, headers, label) -> dict[str, bool]:
    a.app.dependency_overrides[get_embedder] = lambda: FakeEmbedder()
    lid = str(label.id)
    seen = {}
    seen["list"] = lid in a.req("GET", "/api/documents", headers).text
    seen["detail"] = a.req("GET", f"/api/documents/{lid}", headers).status_code == 200
    r = a.req("GET", "/api/search", headers, params={"q": "lisinopril pregnancy", "kind": "passages"})
    seen["search"] = lid in r.text
    seen["search_count"] = r.json()["documents"] > 0
    stream = a.rig.ask(headers, "Can lisinopril be taken during pregnancy?", document_ids=[lid])
    seen["chat_scoped"] = lid in stream.text
    stream = a.rig.ask(headers, "Can lisinopril be taken during pregnancy?")
    seen["chat_all"] = lid in stream.text
    return seen


def test_c2_shared_label_is_invisible_until_added_and_again_after_removal(db, ana, ben, ada):
    a = App(db)
    user, h = ana
    label = add_document(db, ada[0], "lisinopril", visibility="shared", readers=[ben[0]])

    before = _label_visible(a, db, user, h, label)
    assert not any(before.values()), f"before add: {before}"
    cat = a.req("GET", "/api/library/catalogue", h).json()
    assert [c["id"] for c in cat] == [str(label.id)]  # catalogue lists it, by design

    assert a.req("POST", f"/api/library/{label.id}", h).status_code == 201
    during = _label_visible(a, db, user, h, label)
    assert all(during.values()), f"after add: {during}"

    assert a.req("DELETE", f"/api/documents/{label.id}", h).status_code == 204
    after = _label_visible(a, db, user, h, label)
    assert not any(after.values()), f"after removal: {after}"
    # Ana's history detail no longer carries the label's passages
    for c in a.req("GET", "/api/conversations", h).json()["items"]:
        detail = a.req("GET", f"/api/conversations/{c['id']}", h).text
        assert str(label.id) not in detail, "removed label still cited in history detail"

    db.expire_all()
    assert db.get(Document, label.id) is not None
    assert (
        db.execute(
            select(LibraryEntry).where(
                LibraryEntry.user_id == ben[0].id, LibraryEntry.document_id == label.id
            )
        ).first()
        is not None
    )


def test_c2_unready_shared_label_cannot_be_added(db, ana, ada):
    a = App(db)
    for status in ["uploaded", "processing", "failed"]:
        lab = add_document(db, ada[0], "metformin", visibility="shared", status=status)
        assert a.req("POST", f"/api/library/{lab.id}", ana[1]).status_code == 404


# Check 3: admin and user separation


def test_c3_admin_gets_404_on_every_user_route(db, ada, ana, secrets):
    a = App(db)
    a.app.dependency_overrides[get_embedder] = lambda: FakeEmbedder()
    h = ada[1]
    shared = add_document(db, ada[0], "metformin", visibility="shared")
    own = add_document(db, ada[0], "warfarin")
    conv = stored_chat(db, ada[0], "admin conv")
    probes = [
        ("GET", "/api/documents", {}),
        ("GET", f"/api/documents/{own.id}", {}),
        ("GET", f"/api/documents/{shared.id}", {}),
        ("DELETE", f"/api/documents/{own.id}", {}),
        ("POST", "/api/documents", {"files": {"file": ("a.pdf", PDF, "application/pdf")}}),
        ("GET", "/api/library/catalogue", {}),
        ("POST", f"/api/library/{shared.id}", {}),
        ("GET", "/api/conversations", {}),
        ("GET", f"/api/conversations/{conv.id}", {}),
        ("DELETE", f"/api/conversations/{conv.id}", {}),
        ("DELETE", "/api/conversations", {"json": {"confirm": "delete all"}}),
        ("GET", "/api/search", {"params": {"q": "warfarin"}}),
        ("POST", "/api/chat", {"json": {"question": "warfarin dose?"}}),
        ("GET", f"/api/documents/{secrets['doc'].id}", {}),
    ]
    for method, path, kw in probes:
        r = a.req(method, path, h, **kw)
        assert r.status_code == 404, f"admin {method} {path} -> {r.status_code}"
    db.expire_all()
    assert db.get(Document, own.id) is not None and db.get(Conversation, conv.id) is not None
    assert db.execute(select(LibraryEntry).where(LibraryEntry.user_id == ada[0].id)).first() is None
    assert a.store.keys() == set() if hasattr(a.store, "keys") else True


def test_c3_admin_gets_404_before_validation_on_malformed_user_requests(db, ada):
    """User routes do not exist on the admin host: malformed requests answer like a missing route."""
    a = App(db)
    h = ada[1]
    missing = a.req("GET", "/api/admin/no-such-route", h)  # answered by the router, not the admin host rule
    assert missing.status_code == 404 and body_shape(missing) == {"error": "Not Found"}
    seen = {
        "bad uuid": a.req("GET", "/api/documents/not-a-uuid", h),
        "upload no file": a.req("POST", "/api/documents", h),
        "search no q": a.req("GET", "/api/search", h),
        "chat empty": a.req("POST", "/api/chat", h, json={}),
    }
    for name, r in seen.items():
        assert (r.status_code, body_shape(r)) == (404, body_shape(missing)), name


def test_c3_user_cannot_reach_admin_routes(db, ana, ada, settings):
    store = MemoryStore()
    a = App(db, store)
    shared = add_document(db, ada[0], "metformin", visibility="shared")
    user_app_host = ana[1]
    # The same user cookie presented on the admin host
    user_admin_host = dict(user_app_host)
    user_admin_host["X-Cradle-Host"] = "netops.test"
    user_admin_host["Origin"] = "http://netops.test"
    for h, expect in [(user_app_host, {403}), (user_admin_host, {401})]:
        up = a.req("POST", "/api/admin/documents", h, files={"file": ("x.pdf", PDF, "application/pdf")})
        de = a.req("DELETE", f"/api/admin/documents/{shared.id}", h)
        assert up.status_code in expect, up.status_code
        assert de.status_code in expect, de.status_code
    db.expire_all()
    assert db.get(Document, shared.id) is not None
    assert db.execute(select(Document).where(Document.owner_id == ana[0].id)).first() is None
    assert len(getattr(store, "objects", getattr(store, "_objects", {}))) == 0


# Check 4: caps are not renewed by deletion


def test_c4_daily_cap_survives_single_and_bulk_conversation_deletes(db, ben):
    a = App(db)
    user, h = ben
    user.daily_question_limit = 2
    db.flush()
    first = events(a.rig.ask(h))[-1][1]["conversation_id"]
    assert a.req("DELETE", f"/api/conversations/{first}", h).status_code == 204
    assert a.rig.ask(h).status_code == 200
    assert a.req("DELETE", "/api/conversations", h, json={"confirm": "delete all"}).status_code == 204
    again = a.rig.ask(h)
    assert again.status_code == 429 and again.json()["code"] == "daily_limit"
    assert questions_today(db, user.id) == 2


def test_c4_free_turn_allowance_survives_http_deletes(db, ben):
    from tests.test_conversational import pair, plan_json, plans

    a = App(db)
    user, h = ben
    a.app.dependency_overrides[get_settings] = lambda: get_settings().model_copy(
        update={"free_turns_per_day": 2}
    )
    plans(a.rig, *[plan_json(kind="greeting")] * 3)
    c1 = events(a.rig.ask(h, "hi"))[-1][1]["conversation_id"]
    assert a.req("DELETE", f"/api/conversations/{c1}", h).status_code == 204
    events(a.rig.ask(h, "hi"))
    assert a.req("DELETE", "/api/conversations", h, json={"confirm": "delete all"}).status_code == 204
    assert free_turns_today(db, user.id) == 2
    c3 = events(a.rig.ask(h, "hi"))[-1][1]["conversation_id"]
    question, _ = pair(db, c3)
    assert question.metrics == {}, "third greeting was free after deletes"


def test_c4_upload_throttle_not_renewed_by_deleting_documents(db, ana):
    a = App(db)
    a.app.state.upload_throttle = SlidingWindow(2, 3600)
    h = ana[1]
    for _ in range(2):
        r = upload(a.client, h, "metformin.pdf", PDF)
        assert r.status_code == 201, r.text
        assert a.req("DELETE", f"/api/documents/{r.json()['id']}", h).status_code == 204
    third = upload(a.client, h, "metformin.pdf", PDF)
    assert third.status_code == 429


def test_c4_add_throttle_not_renewed_by_remove(db, ana, ada):
    a = App(db)
    a.app.state.library_add_throttle = SlidingWindow(2, 3600)
    h = ana[1]
    lab = add_document(db, ada[0], "lisinopril", visibility="shared")
    for _ in range(2):
        assert a.req("POST", f"/api/library/{lab.id}", h).status_code == 201
        assert a.req("DELETE", f"/api/documents/{lab.id}", h).status_code == 204
    assert a.req("POST", f"/api/library/{lab.id}", h).status_code == 429


def test_c4_list_throttle_not_renewed_by_deleting(db, ana):
    a = App(db)
    a.app.state.documents_list_throttle = SlidingWindow(2, 60)
    h = ana[1]
    doc = add_document(db, ana[0], "warfarin")
    assert a.req("GET", "/api/documents", h).status_code == 200
    assert a.req("DELETE", f"/api/documents/{doc.id}", h).status_code == 204
    assert a.req("GET", "/api/documents", h).status_code == 200
    assert a.req("GET", "/api/documents", h).status_code == 429


# Check 5: error bodies


def test_c5_error_bodies_carry_no_trace_or_foreign_ids(db, ana, ben, secrets):
    s = secrets
    app = make_app(db)

    def boom():
        raise RuntimeError("internal-secret-detail /srv/cradle/db.py line 42 " + str(s["user"].id))

    app.dependency_overrides[get_embedder] = boom
    app.dependency_overrides[get_store] = lambda: MemoryStore()
    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.get("/api/search", headers=ben[1], params={"q": "warfarin"})
        assert r.status_code == 500
        assert set(r.json()) == {"error", "request_id"}
        assert not TRACE.search(r.text) and "internal-secret-detail" not in r.text
        assert_clean(r.text, s, "500 body")

        bad = upload(c, ben[1], "evil.pdf", b"%PDF-1.4 broken" + b"\x00" * 50)
        assert bad.status_code in (415, 422), bad.status_code
        assert not TRACE.search(bad.text)

        for method, path in [
            ("GET", f"/api/documents/{s['doc'].id}"),
            ("GET", f"/api/conversations/{s['conv'].id}"),
            ("GET", "/api/documents/not-a-uuid"),
            ("POST", "/api/chat"),
        ]:
            r = c.request(method, path, headers=ben[1], json={"question": ""} if method == "POST" else None)
            assert not TRACE.search(r.text), r.text
            assert_clean(r.text, s, f"{method} {path}")
            assert "detail" not in r.json() or not isinstance(r.json().get("detail"), list)


def test_c5_failed_ingest_error_is_generic(db, ana):
    from contextlib import nullcontext

    from fastapi import Depends

    from cradle.ingest.pipeline import Ingestor, get_ingestor
    from tests.conftest import make_app as _make

    class Exploding(FakeEmbedder):
        def embed_documents(self, texts):
            raise RuntimeError("SECRET-INTERNAL host=10.0.0.5 key=sk-fake trace")

    store = MemoryStore()
    app = _make(db)
    app.dependency_overrides[get_store] = lambda: store
    app.dependency_overrides[get_ingestor] = lambda st=Depends(get_store): Ingestor(
        sessions=lambda: nullcontext(db), store=st, embedder=Exploding()
    )
    with TestClient(app) as c:
        r = upload(c, ana[1], "metformin.pdf", PDF)
        assert r.status_code == 201
        rows = c.get("/api/documents", headers=ana[1]).json()
        assert rows[0]["status"] == "failed"
        assert "SECRET-INTERNAL" not in json.dumps(rows) and "sk-fake" not in json.dumps(rows)


def test_c5_sse_error_frame_is_generic(db, ben):
    a = App(db)
    a.rig.script.error = RuntimeError("SECRET-MODEL-ERR /app/cradle/answer/claude.py line 9")
    r = a.rig.ask(ben[1])
    assert r.status_code == 200
    assert "SECRET-MODEL-ERR" not in r.text and not TRACE.search(r.text)
    assert any(n == "error" for n, _ in events(r))
