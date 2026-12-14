"""PR 8: the library. Shared labels as a catalogue, adding and removing them, the richer document rows
(kind, sections, times cited, reading progress), and the IDOR probes for every new route."""

import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import delete, event, select, text

from cradle.core.db import get_engine
from cradle.core.throttle import SlidingWindow
from cradle.documents.routes import progress_of
from cradle.embeddings.client import EmbeddingError
from cradle.ingest import pipeline
from cradle.ingest.pipeline import Ingestor
from cradle.models import EMBED_DIMENSIONS, Document, LibraryEntry, Message
from cradle.storage import MemoryStore, get_store
from tests.fakes import FakeEmbedder
from tests.test_conversations import Api, chat, chunks_of, citation
from tests.test_documents import ADMIN_EMAIL, PDF, account, upload
from tests.test_retrieval import add_document
from tests.test_retrieval import search as retrieve

API_DIR = Path(__file__).resolve().parent.parent


@pytest.fixture
def ana(db, settings):
    return account(db, settings)


@pytest.fixture
def ben(db, settings):
    return account(db, settings)


@pytest.fixture
def admin(db, settings):
    return account(db, settings, kind="admin", email=ADMIN_EMAIL)


def label(db, admin, name="metformin", status="ready", readers=()):
    return add_document(
        db, admin[0], name, visibility="shared", status=status, readers=[r[0] for r in readers]
    )


def entries(db, user) -> set[uuid.UUID]:
    return set(db.execute(select(LibraryEntry.document_id).where(LibraryEntry.user_id == user.id)).scalars())


# The document rows


def test_an_upload_reports_its_kind_and_reading_progress(api, ana):
    body = upload(api, ana[1], "metformin.pdf", PDF).json()
    assert body["kind"] == "upload" and body["times_cited"] == 0 and body["section_count"] is None
    assert body["progress"] == {"pages_done": 0, "page_count": 23, "seconds_left": None}


def test_a_ready_document_lists_its_sections_and_count(api, ana):
    doc_id = upload(api, ana[1], "metformin.pdf", PDF).json()["id"]  # ingest runs before the response
    [row] = api.get("/api/documents", headers=ana[1]).json()
    assert row["status"] == "ready" and row["progress"] is None and row["section_count"] > 10
    detail = api.get(f"/api/documents/{doc_id}", headers=ana[1]).json()
    sections = detail["sections"]
    assert len(sections) == row["section_count"] == detail["section_count"]
    assert sections[0] == {"label": "Highlights of prescribing information", "page": 1}
    assert {"label": "1 Indications and usage", "page": 3} in sections
    assert any(s["label"] == "2.1 Adult dosage" for s in sections)
    pages = [s["page"] for s in sections]
    assert pages == sorted(pages)


@pytest.mark.parametrize("status", ["uploaded", "processing", "failed"])
def test_sections_are_null_until_ready(api, db, ana, status):
    doc = add_document(db, ana[0], "metformin", status=status)
    detail = api.get(f"/api/documents/{doc.id}", headers=ana[1]).json()
    assert detail["sections"] is None and detail["section_count"] is None
    assert (detail["progress"] is None) == (status == "failed")


def test_times_cited_counts_only_the_callers_own_answers(api, db, ana, ben, admin):
    doc = label(db, admin, readers=[ana, ben])
    first, second = chunks_of(db, doc)[:2]
    # Two citations in one answer count once; a second answer counts again.
    chat(db, ana[0], "one", citations=[citation(1, first, doc), citation(2, second, doc)])
    chat(db, ana[0], "two", citations=[citation(1, first, doc), {"document_id": "junk"}, "junk"])
    chat(db, ben[0], "bens", citations=[citation(1, first, doc)])
    conversation = chat(db, ana[0], "three", outcome=None)
    db.add(
        Message(
            conversation_id=conversation.id, role="user", content="q", citations=[citation(1, first, doc)]
        )
    )
    db.flush()
    [row] = api.get("/api/documents", headers=ana[1]).json()
    assert row["times_cited"] == 2
    assert api.get(f"/api/documents/{doc.id}", headers=ana[1]).json()["times_cited"] == 2
    [row] = api.get("/api/documents", headers=ben[1]).json()
    assert row["times_cited"] == 1


# The catalogue


def test_the_catalogue_lists_ready_shared_labels_not_yet_added_by_title(api, db, ana, admin):
    warfarin = label(db, admin, "warfarin")
    atorvastatin = label(db, admin, "atorvastatin")
    label(db, admin, "metformin", readers=[ana])  # already added
    label(db, admin, "sertraline", status="processing")  # not ready
    add_document(db, ana[0], "lisinopril")  # private, even her own
    body = api.get("/api/library/catalogue", headers=ana[1]).json()
    assert set(body) == {"rows", "total"} and body["total"] == 2
    assert [c["id"] for c in body["rows"]] == [str(atorvastatin.id), str(warfarin.id)]
    assert set(body["rows"][0]) == {"id", "title", "page_count"}


# Adding


def test_adding_a_label_puts_it_in_the_library_once(api, db, ana, admin):
    doc = label(db, admin)
    first = api.post(f"/api/library/{doc.id}", headers=ana[1])
    assert first.status_code == 201
    assert (
        first.json()["id"] == str(doc.id)
        and first.json()["kind"] == "label"
        and first.json()["mine"] is False
    )
    again = api.post(f"/api/library/{doc.id}", headers=ana[1])
    assert again.status_code == 200 and again.json()["id"] == str(doc.id)
    assert entries(db, ana[0]) == {doc.id}
    assert [d["id"] for d in api.get("/api/documents", headers=ana[1]).json()] == [str(doc.id)]
    assert api.get("/api/library/catalogue", headers=ana[1]).json() == {"rows": [], "total": 0}


def test_only_ready_shared_labels_can_be_added(api, db, ana, ben, admin):
    own = add_document(db, ana[0], "warfarin")
    bens = add_document(db, ben[0], "sertraline")
    unready = label(db, admin, "metformin", status="processing")
    missing = uuid.uuid4()
    answers = [
        api.post(f"/api/library/{doc_id}", headers=ana[1])
        for doc_id in (own.id, bens.id, unready.id, missing)
    ]
    assert {(r.status_code, r.json()["error"]) for r in answers} == {(404, "Document not found.")}
    assert entries(db, ana[0]) == set()


def test_the_number_of_labels_one_person_adds_is_limited(api, db, ana, admin, settings, monkeypatch):
    monkeypatch.setattr(settings, "library_shared_limit", 1)
    first, second = label(db, admin, "metformin"), label(db, admin, "warfarin")
    assert api.post(f"/api/library/{first.id}", headers=ana[1]).status_code == 201
    refused = api.post(f"/api/library/{second.id}", headers=ana[1])
    assert refused.status_code == 409 and "up to 1 public labels" in refused.json()["error"]
    assert api.post(f"/api/library/{first.id}", headers=ana[1]).status_code == 200  # already there
    assert api.delete(f"/api/documents/{first.id}", headers=ana[1]).status_code == 204
    assert api.post(f"/api/library/{second.id}", headers=ana[1]).status_code == 201


def test_adds_have_their_own_hourly_allowance_checked_before_the_lookup(api, db, ana, admin):
    api.app.state.library_add_throttle = SlidingWindow(1, 3600)
    first, second = label(db, admin, "metformin"), label(db, admin, "warfarin")
    assert api.post(f"/api/library/{first.id}", headers=ana[1]).status_code == 201
    refused = api.post(f"/api/library/{second.id}", headers=ana[1])
    assert refused.status_code == 429 and "an hour" in refused.json()["error"]
    probe = api.post(f"/api/library/{uuid.uuid4()}", headers=ana[1])  # no probing ids past the limit
    assert probe.status_code == 429


def test_adding_labels_never_spends_the_upload_allowance(api, db, ana, admin):
    api.app.state.upload_throttle = SlidingWindow(1, 3600)
    first, second = label(db, admin, "metformin"), label(db, admin, "warfarin")
    assert api.post(f"/api/library/{first.id}", headers=ana[1]).status_code == 201
    assert api.post(f"/api/library/{second.id}", headers=ana[1]).status_code == 201
    assert upload(api, ana[1], "a.txt", b"notes").status_code == 201


def test_a_label_deleted_between_lookup_and_insert_is_a_404(api, db, ana, admin):
    doc = label(db, admin)

    @event.listens_for(db, "do_orm_execute")
    def delete_first(state):
        if state.is_insert and "library_entries" in str(state.statement):
            state.session.connection().execute(delete(Document).where(Document.id == doc.id))

    try:
        response = api.post(f"/api/library/{doc.id}", headers=ana[1])
    finally:
        event.remove(db, "do_orm_execute", delete_first)
    assert (response.status_code, response.json()["error"]) == (404, "Document not found.")


def test_the_document_list_is_rate_limited_per_person(api, db, ana, ben):
    api.app.state.documents_list_throttle = SlidingWindow(1, 60)
    assert api.get("/api/documents", headers=ana[1]).status_code == 200
    refused = api.get("/api/documents", headers=ana[1])
    assert (
        refused.status_code == 429
        and refused.json()["error"] == "Too many requests. Wait a minute and try again."
    )
    assert api.get("/api/documents", headers=ben[1]).status_code == 200


def test_me_gives_user_accounts_the_real_upload_limits(api, db, ana, admin, settings):
    body = api.get("/api/me", headers=ana[1]).json()
    assert body["upload_max_bytes"] == settings.upload_max_bytes
    assert body["accepted_types"] == [".pdf", ".txt", ".md", ".markdown"]
    body = api.get("/api/me", headers=admin[1]).json()
    assert body["upload_max_bytes"] is None and body["accepted_types"] is None


# Removing


def test_removing_a_label_from_one_library_leaves_the_others(api, db, ana, ben, admin):
    doc = label(db, admin, readers=[ana, ben])
    assert api.delete(f"/api/documents/{doc.id}", headers=ana[1]).status_code == 204
    assert api.get("/api/documents", headers=ana[1]).json() == []
    assert [c["id"] for c in api.get("/api/library/catalogue", headers=ana[1]).json()["rows"]] == [
        str(doc.id)
    ]
    assert [d["id"] for d in api.get("/api/documents", headers=ben[1]).json()] == [str(doc.id)]
    assert entries(db, ben[0]) == {doc.id} and db.get(Document, doc.id) is not None
    assert api.delete(f"/api/documents/{doc.id}", headers=ana[1]).status_code == 404  # nothing left to remove


def test_a_label_not_in_the_library_cannot_be_removed_or_read(api, db, ana, admin):
    doc = label(db, admin)
    assert api.delete(f"/api/documents/{doc.id}", headers=ana[1]).status_code == 404
    assert api.get(f"/api/documents/{doc.id}", headers=ana[1]).status_code == 404


# Isolation (IDOR probes)


def test_ben_cannot_add_remove_read_or_count_anas_private_documents(api, db, ana, ben):
    secret = add_document(db, ana[0], "warfarin")
    chat(db, ana[0], "hers", citations=[citation(1, chunks_of(db, secret)[0], secret)])
    assert api.post(f"/api/library/{secret.id}", headers=ben[1]).status_code == 404
    assert api.delete(f"/api/documents/{secret.id}", headers=ben[1]).status_code == 404
    assert api.get(f"/api/documents/{secret.id}", headers=ben[1]).status_code == 404
    assert api.get("/api/documents", headers=ben[1]).json() == []
    assert api.get("/api/library/catalogue", headers=ben[1]).json() == {"rows": [], "total": 0}
    assert entries(db, ben[0]) == set() and db.get(Document, secret.id) is not None
    [row] = api.get("/api/documents", headers=ana[1]).json()
    assert row["times_cited"] == 1


def test_admin_accounts_get_404_on_every_library_route(api, db, admin):
    doc = label(db, admin)
    headers = admin[1]
    answers = [
        api.get("/api/documents", headers=headers),
        api.get(f"/api/documents/{doc.id}", headers=headers),
        api.delete(f"/api/documents/{doc.id}", headers=headers),
        upload(api, headers, "a.txt", b"x"),
        api.get("/api/library/catalogue", headers=headers),
        api.post(f"/api/library/{doc.id}", headers=headers),
    ]
    assert [r.status_code for r in answers] == [404] * len(answers)
    assert db.get(Document, doc.id) is not None


# Visibility through chat retrieval, search and conversation detail


def test_a_label_is_searchable_only_while_it_is_in_the_library(db, settings, ana):
    owner, _ = account(db, settings, kind="admin", email=ADMIN_EMAIL)
    api = Api(db)
    api.app.dependency_overrides[get_store] = MemoryStore
    doc = add_document(db, owner, "warfarin", visibility="shared")
    passage = chunks_of(db, doc)[0]
    conversation = chat(db, ana[0], "INR", citations=[citation(1, passage, doc)])

    def seen() -> tuple[bool, bool, int, bool]:
        retrieved = any(
            p.document_id == doc.id for p in retrieve(db, ana[0], "warfarin INR", top_k=20).passages
        )
        found = api.get("/api/search", ana[1], q="warfarin INR", kind="passages").json()
        detail = api.get(f"/api/conversations/{conversation.id}", ana[1]).json()
        return (
            retrieved,
            any(g["document_id"] == str(doc.id) for g in found["passages"]),
            found["documents"],
            [p["number"] for p in detail["passages"]] == [1],
        )

    assert seen() == (False, False, 0, False)  # in the catalogue only
    assert api.client.post(f"/api/library/{doc.id}", headers=ana[1]).status_code == 201
    assert seen() == (True, True, 1, True)
    assert api.delete(f"/api/documents/{doc.id}", ana[1]).status_code == 204
    assert seen() == (False, False, 0, False)


def test_chat_answers_from_a_label_only_while_it_is_in_the_library(db, settings, ana, admin):
    from tests.test_chat import Rig, events, names

    rig = Rig(db)
    rig.app.dependency_overrides[get_store] = MemoryStore
    doc = label(db, admin, "warfarin")

    def answered() -> bool:
        stream = events(rig.ask(ana[1], document_ids=[str(doc.id)]))
        return names(stream)[-2:] != ["refusal", "done"]

    assert not answered()  # in the catalogue only: the pick finds nothing
    assert rig.client.post(f"/api/library/{doc.id}", headers=ana[1]).status_code == 201
    assert answered()
    assert rig.client.delete(f"/api/documents/{doc.id}", headers=ana[1]).status_code == 204
    assert not answered()


# Reading progress


def test_progress_estimates_the_time_left_from_the_pages_done():
    start = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    doc = Document(status="processing", page_count=40, pages_done=0, processing_started_at=start)
    later = start + timedelta(seconds=10)
    assert progress_of(doc, later).model_dump() == {"pages_done": 0, "page_count": 40, "seconds_left": None}
    doc.pages_done = 10
    assert progress_of(doc, later).seconds_left == 30  # 10 s for a quarter, so 30 s for the rest
    doc.pages_done = None
    doc.status = "uploaded"
    assert progress_of(doc, later).model_dump() == {"pages_done": 0, "page_count": 40, "seconds_left": None}
    text_doc = Document(status="processing", page_count=None, pages_done=1, processing_started_at=start)
    assert progress_of(text_doc, later).model_dump() == {
        "pages_done": 1,
        "page_count": None,
        "seconds_left": None,
    }
    doc.status = "ready"
    assert progress_of(doc, later) is None


class SpyEmbedder(FakeEmbedder):
    """Reads the document row each time a batch is sent, as GET /api/documents would."""

    def __init__(self, db, document_id, clock):
        super().__init__()
        self.db, self.document_id, self.clock = db, document_id, clock
        self.seen: list[tuple[str, int | None, int | None]] = []

    def embed_documents(self, texts):
        doc = self.db.get(Document, self.document_id)
        progress = progress_of(doc, self.clock() + timedelta(seconds=6))
        self.seen.append((doc.status, doc.pages_done, progress.seconds_left if progress else None))
        return super().embed_documents(texts)


def test_ingest_records_pages_done_as_batches_finish(db, ana, monkeypatch):
    monkeypatch.setattr(pipeline, "EMBED_BATCH", 8)
    store = MemoryStore()
    store.put("documents/progress-test", PDF, "application/pdf")
    doc = Document(
        owner_id=ana[0].id,
        title="metformin",
        filename="metformin.pdf",
        r2_key="documents/progress-test",
        mime_type="application/pdf",
        size_bytes=len(PDF),
        page_count=23,
        status="uploaded",
    )
    db.add(doc)
    db.flush()
    start = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    spy = SpyEmbedder(db, doc.id, lambda: start)
    ingestor = Ingestor(sessions=lambda: nullcontext(db), store=store, embedder=spy, now=lambda: start)
    ingestor.run(doc.id)

    assert len(spy.seen) > 3
    assert spy.seen[0] == ("processing", 0, None)  # parsed, no batch done: no estimate yet
    done = [pages for _, pages, _ in spy.seen]
    assert done == sorted(done) and done[-1] < 23
    assert all(seconds is not None and seconds > 0 for _, _, seconds in spy.seen[1:])
    db.refresh(doc)
    assert doc.status == "ready" and doc.pages_done == 23 and doc.processing_started_at == start
    assert doc.section_count == len({(c.section, c.heading) for c in chunks_of(db, doc) if c.heading})

    spy.seen.clear()
    ingestor.run(doc.id)  # a rerun starts its progress again
    assert spy.seen[0] == ("processing", 0, None)


class DeletingEmbedder(FakeEmbedder):
    """Deletes the document while its first batch is being embedded, as a person might mid read."""

    def __init__(self, db, document_id, fail=False):
        super().__init__()
        self.db, self.document_id, self.fail = db, document_id, fail

    def embed_documents(self, texts):
        self.db.execute(delete(Document).where(Document.id == self.document_id))
        self.db.commit()  # as the separate request that deleted it would
        if self.fail:
            raise EmbeddingError("provider down")
        return super().embed_documents(texts)


def test_a_document_deleted_while_it_is_read_ends_the_job_quietly(db, ana):
    store = MemoryStore()
    store.put("documents/deleted-test", b"Take with food. Store dry.", "text/plain")
    doc = Document(
        owner_id=ana[0].id,
        title="notes",
        filename="notes.txt",
        r2_key="documents/deleted-test",
        mime_type="text/plain",
        size_bytes=26,
        status="uploaded",
    )
    db.add(doc)
    db.flush()
    document_id = doc.id
    Ingestor(sessions=lambda: nullcontext(db), store=store, embedder=DeletingEmbedder(db, document_id)).run(
        document_id
    )
    assert db.execute(select(Document).where(Document.id == document_id)).first() is None


def test_a_document_deleted_while_read_whose_job_then_fails_ends_quietly(db, ana):
    store = MemoryStore()
    store.put("documents/deleted-fail", b"Take with food.", "text/plain")
    doc = Document(
        owner_id=ana[0].id,
        title="notes",
        filename="notes.txt",
        r2_key="documents/deleted-fail",
        mime_type="text/plain",
        size_bytes=15,
        status="uploaded",
    )
    db.add(doc)
    db.flush()
    document_id = doc.id
    embedder = DeletingEmbedder(db, document_id, fail=True)
    Ingestor(sessions=lambda: nullcontext(db), store=store, embedder=embedder).run(document_id)  # no raise
    assert db.execute(select(Document).where(Document.id == document_id)).first() is None


def test_the_estimate_is_timed_from_the_first_batch_not_the_download(db, ana):
    store = MemoryStore()
    store.put("documents/clock", PDF, "application/pdf")
    doc = Document(
        owner_id=ana[0].id,
        title="metformin",
        filename="metformin.pdf",
        r2_key="documents/clock",
        mime_type="application/pdf",
        size_bytes=len(PDF),
        page_count=23,
        status="uploaded",
    )
    db.add(doc)
    db.flush()
    start = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    times = iter([start, start + timedelta(seconds=100), start + timedelta(seconds=200)])
    ingestor = Ingestor(
        sessions=lambda: nullcontext(db), store=store, embedder=FakeEmbedder(), now=lambda: next(times)
    )
    ingestor.run(doc.id)
    db.refresh(doc)
    assert doc.processing_started_at == start  # the clock is read once, when parsing is done


# Migration 0006


def test_the_migration_gives_existing_users_the_shared_labels_and_drops_cleanly():
    config = Config(str(API_DIR / "alembic.ini"))
    engine = get_engine()
    ids = {name: uuid.uuid4() for name in ("user", "admin", "shared", "unready", "private")}
    command.downgrade(config, "0005")
    try:
        with engine.begin() as conn:
            for name, kind in (("user", "user"), ("admin", "admin")):
                conn.execute(
                    text(
                        "INSERT INTO users (id, google_sub, email, name, kind, is_active)"
                        " VALUES (:id, :sub, :email, '', :kind, true)"
                    ),
                    {
                        "id": ids[name],
                        "sub": f"m-{ids[name]}",
                        "email": f"{ids[name].hex[:12]}@m.test",
                        "kind": kind,
                    },
                )
            for name, visibility, status in (
                ("shared", "shared", "ready"),
                ("unready", "shared", "processing"),
                ("private", "private", "ready"),
            ):
                conn.execute(
                    text(
                        "INSERT INTO documents (id, owner_id, visibility, title, filename, r2_key, mime_type,"
                        " size_bytes, status) VALUES (:id, :owner, :visibility, 't', 't.pdf', :key,"
                        " 'application/pdf', 1, :status)"
                    ),
                    {
                        "id": ids[name],
                        "owner": ids["admin"],
                        "visibility": visibility,
                        "key": f"m/{ids[name]}",
                        "status": status,
                    },
                )
            for ordinal, (section, heading) in enumerate(
                [("1", "Uses"), ("1", "Uses"), ("2.1", "Dose"), (None, None)]
            ):
                conn.execute(
                    text(
                        "INSERT INTO chunks (id, document_id, ordinal, section, heading, page_start,"
                        " page_end, text, token_count, embedding) VALUES (:id, :doc, :ordinal, :section,"
                        " :heading, 1, 1, 'x', 1, CAST(:embedding AS vector))"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "doc": ids["shared"],
                        "ordinal": ordinal,
                        "section": section,
                        "heading": heading,
                        "embedding": "[" + ",".join(["0.1"] * EMBED_DIMENSIONS) + "]",
                    },
                )
        command.upgrade(config, "head")
        with engine.connect() as conn:
            rows = conn.execute(
                text("SELECT user_id, document_id FROM library_entries WHERE user_id IN (:u, :a)"),
                {"u": ids["user"], "a": ids["admin"]},
            ).all()
            assert set(rows) == {(ids["user"], ids["shared"])}  # ready shared labels only
            counts = dict(
                conn.execute(
                    text("SELECT id, section_count FROM documents WHERE id IN (:s, :n, :p)"),
                    {"s": ids["shared"], "n": ids["unready"], "p": ids["private"]},
                ).all()
            )
            assert counts == {ids["shared"]: 2, ids["unready"]: None, ids["private"]: 0}
        command.downgrade(config, "0005")
        with engine.connect() as conn:
            assert conn.execute(text("SELECT to_regclass('library_entries')")).scalar() is None
            columns = set(
                conn.execute(
                    text("SELECT column_name FROM information_schema.columns WHERE table_name = 'documents'")
                ).scalars()
            )
            assert not columns & {"pages_done", "processing_started_at", "section_count"}
    finally:
        command.upgrade(config, "head")
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM documents WHERE owner_id = :a"), {"a": ids["admin"]})
            conn.execute(
                text("DELETE FROM users WHERE id IN (:u, :a)"), {"u": ids["user"], "a": ids["admin"]}
            )
