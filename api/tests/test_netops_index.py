"""Netops PR 10: the search index panel and rebuilding it. Real Postgres and pgvector; fake embedders, one
per model, so the tests can tell which model wrote each stored vector."""

import uuid
from collections.abc import Sequence
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from cradle import audit
from cradle.admin import index as index_module
from cradle.admin.index import LOCK_KEY, OWNER_KEY, Rebuilder, get_rebuilder, recover_interrupted
from cradle.embeddings import client as embeddings_client
from cradle.embeddings import live
from cradle.embeddings.client import EmbeddingError, passage_text
from cradle.models import AuditLog, Chunk, Document, IndexBuild, IndexState
from tests.fakes import FakeEmbedder, bag_of_words
from tests.test_documents import ADMIN_EMAIL, PDF, account, upload


class NewModel(FakeEmbedder):
    """A second model: its vectors differ from the first one's for the same text."""

    model = "fake-v2"

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.document_calls.append(len(texts))
        return [bag_of_words("v2marker " + t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return bag_of_words("v2marker " + text)


class Breaks(NewModel):
    """Fails on the given call, after earlier batches succeeded."""

    def __init__(self, on_call: int) -> None:
        super().__init__()
        self.on_call = on_call

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if len(self.document_calls) + 1 >= self.on_call:
            raise EmbeddingError("provider down")
        return super().embed_documents(texts)


def close(a, b) -> bool:
    return all(abs(x - y) < 1e-5 for x, y in zip(list(a), list(b), strict=True))


@pytest.fixture
def admin(db, settings):
    return account(db, settings, kind="admin", email=ADMIN_EMAIL)


@pytest.fixture
def new_model(api, db, monkeypatch):
    """Rebuilds embed with NewModel; any lookup of fake-v2 (queries, ingests) gets the same fake."""
    model = NewModel()
    api.app.dependency_overrides[get_rebuilder] = lambda: Rebuilder(
        sessions=lambda: nullcontext(db), embedder=model
    )
    monkeypatch.setattr(
        embeddings_client, "embedder_for_model", lambda name: model if name == model.model else None
    )
    return model


def shared_label(api, headers) -> uuid.UUID:
    response = upload(api, headers, "metformin.pdf", PDF, "/api/admin/documents")
    assert response.status_code == 201
    return uuid.UUID(response.json()["id"])


def chunks(db) -> list[Chunk]:
    db.expire_all()
    return list(db.execute(select(Chunk).order_by(Chunk.id)).scalars())


def next_vectors(db) -> list:
    return list(db.execute(select(Chunk.embedding_next)).scalars())


def state(db) -> IndexState:
    db.expire_all()
    return db.execute(select(IndexState)).scalar_one()


def rebuild(api, headers, **body):
    return api.post("/api/admin/index/rebuild", json=body, headers=headers)


def test_the_panel_describes_the_live_index_and_estimates_a_rebuild(api, db, admin, new_model, settings):
    _, headers = admin
    shared_label(api, headers)
    info = api.get("/api/admin/index", headers=headers).json()
    passages = len(chunks(db))
    tokens = sum(c.token_count for c in chunks(db))
    assert info["model"] == "fake-bag-of-words" and info["target_model"] == "fake-v2"
    assert info["dimensions"] == 1024 and info["passages"] == passages
    assert info["splitting"] and info["search"]
    assert info["last_rebuilt"] is None and info["running"] is None
    assert info["estimate"]["cost_usd"] == round(
        tokens / 1_000_000 * settings.embed_usd_per_million_tokens, 4
    )
    assert info["estimate"]["seconds"] >= 1


def test_a_rebuild_re_embeds_every_passage_and_swaps_the_model(api, db, admin, new_model):
    actor, headers = admin
    shared_label(api, headers)
    before = {c.id: list(c.embedding) for c in chunks(db)}
    response = rebuild(api, headers, reason="New model")
    assert response.status_code == 202, response.text

    after = chunks(db)
    assert {c.id for c in after} == set(before)
    for c in after:
        assert close(c.embedding, bag_of_words("v2marker " + passage_text(c.section, c.heading, c.text)))
    assert all(v is None for v in next_vectors(db))
    current = state(db)
    assert (current.live_model, current.building_model, current.build_id) == ("fake-v2", None, None)
    build = db.execute(select(IndexBuild)).scalar_one()
    assert build.status == "finished" and build.total == len(after) and build.reason == "New model"
    actions = [a.action for a in db.execute(select(AuditLog).order_by(AuditLog.id)).scalars()]
    assert actions[-2:] == ["index.rebuild_start", "index.rebuild_finish"]
    finish = db.execute(select(AuditLog).where(AuditLog.action == "index.rebuild_finish")).scalar_one()
    assert finish.actor_id == actor.id and finish.details["passages"] == len(after)
    assert all(d.embed_model == "fake-v2" for d in db.execute(select(Document)).scalars())

    info = api.get("/api/admin/index", headers=headers).json()
    assert info["model"] == "fake-v2" and info["last_rebuilt"]["passages"] == len(after)
    assert info["last_rebuilt"]["actor"]["email"] == ADMIN_EMAIL
    # Questions now embed with the new model: their vectors match the swapped passages.
    assert live.query_embedder(db, FakeEmbedder()).model == "fake-v2"


def test_only_one_rebuild_runs_at_a_time(api, db, admin, new_model):
    _, headers = admin
    running = IndexBuild(id=uuid.uuid4(), status="running", model="fake-v2")
    db.add(running)
    db.flush()
    current = state(db)
    current.build_id, current.building_model = running.id, "fake-v2"
    db.flush()
    response = rebuild(api, headers)
    assert response.status_code == 409 and "already running" in response.json()["error"]
    assert db.execute(select(IndexBuild)).scalars().all() == [running]


def test_a_claim_racing_on_another_connection_is_refused_by_the_advisory_lock(
    api, db, admin, new_model, database
):
    _, headers = admin
    other = database.connect()
    try:
        assert other.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY}).scalar()
        assert rebuild(api, headers).status_code == 409
    finally:
        other.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_KEY})
        other.close()
    assert db.execute(select(IndexBuild)).first() is None


def test_a_failed_rebuild_leaves_the_live_index_untouched(api, db, admin, monkeypatch):
    _, headers = admin
    shared_label(api, headers)
    monkeypatch.setattr(index_module, "BATCH", 2)  # several batches, so the failure comes part way through
    broken = Breaks(on_call=2)
    api.app.dependency_overrides[get_rebuilder] = lambda: Rebuilder(
        sessions=lambda: nullcontext(db), embedder=broken
    )
    before = {c.id: list(c.embedding) for c in chunks(db)}
    assert rebuild(api, headers).status_code == 202

    for c in chunks(db):
        assert close(c.embedding, before[c.id])
    assert all(v is None for v in next_vectors(db))
    current = state(db)
    assert (current.live_model, current.building_model, current.build_id) == ("fake-bag-of-words", None, None)
    build = db.execute(select(IndexBuild)).scalar_one()
    assert build.status == "failed" and "unchanged" in (build.error or "")
    assert db.execute(select(AuditLog).where(AuditLog.action == "index.rebuild_failed")).scalar_one()
    assert api.get("/api/admin/index", headers=headers).json()["running"] is None


def test_the_swap_is_one_transaction(api, db, admin, new_model, monkeypatch):
    """A failure at the very end of the swap rolls back every moved vector and the model change."""
    _, headers = admin
    shared_label(api, headers)
    before = {c.id: list(c.embedding) for c in chunks(db)}
    real = audit.record

    def fail_on_finish(session, action, **kwargs):
        if action == "index.rebuild_finish":
            raise RuntimeError("disk full")
        return real(session, action, **kwargs)

    monkeypatch.setattr(index_module.audit, "record", fail_on_finish)
    assert rebuild(api, headers).status_code == 202
    for c in chunks(db):
        assert close(c.embedding, before[c.id])
    assert state(db).live_model == "fake-bag-of-words"
    assert db.execute(select(IndexBuild)).scalar_one().status == "failed"


def test_passages_added_during_the_build_are_embedded_before_the_swap(api, db, admin, new_model, monkeypatch):
    """An ingest commits its passages after the batches finished, just before the swap takes the state row:
    the swap embeds them in its own transaction, so no passage is left without a vector of the new model."""
    _, headers = admin
    doc_id = shared_label(api, headers)
    added: list[uuid.UUID] = []
    locks: list[str] = []
    real = live.state

    def ingest_just_before_the_swap(session, *, lock=None):
        if lock == "update":
            locks.append(lock)
        if len(locks) == 2 and not added:  # the first update lock is the claim in POST, the second the swap
            chunk = Chunk(
                document_id=doc_id,
                ordinal=9999,
                page_start=1,
                page_end=1,
                text="Late passage about grapefruit juice",
                token_count=6,
                embedding=bag_of_words("Late passage about grapefruit juice"),
            )
            session.add(chunk)
            session.commit()
            added.append(chunk.id)
        return real(session, lock=lock)

    monkeypatch.setattr(index_module.live, "state", ingest_just_before_the_swap)
    assert rebuild(api, headers).status_code == 202
    assert added
    late = db.get(Chunk, added[0])
    db.refresh(late)
    assert late is not None and close(
        late.embedding, bag_of_words("v2marker Late passage about grapefruit juice")
    )
    assert all(v is None for v in next_vectors(db))
    assert db.execute(select(IndexBuild)).scalar_one().status == "finished"


def test_an_ingest_during_a_build_writes_both_models(api, db, admin, new_model):
    _, headers = admin
    shared_label(api, headers)  # live model is now fake-bag-of-words
    current = state(db)
    current.building_model = "fake-v2"
    db.flush()
    doc_id = shared_label(api, headers)
    for c in db.execute(select(Chunk).where(Chunk.document_id == doc_id)).scalars():
        body = passage_text(c.section, c.heading, c.text)
        assert close(c.embedding, bag_of_words(body))
        assert close(c.embedding_next, bag_of_words("v2marker " + body))


def test_an_ingest_finishing_after_a_swap_uses_the_new_live_model(api, db, admin, new_model, monkeypatch):
    """It embedded with the old model, then the swap committed before its insert: it re-reads the state
    under the row lock and stores vectors of the model now live."""
    _, headers = admin
    shared_label(api, headers)
    real = live.state

    def swap_first(session, *, lock=None):
        row = real(session, lock=lock)
        if lock is not None:
            row.live_model = "fake-v2"
        return row

    monkeypatch.setattr("cradle.ingest.pipeline.live.state", swap_first)
    doc_id = shared_label(api, headers)
    doc = db.get(Document, doc_id)
    db.refresh(doc)
    assert doc is not None and doc.embed_model == "fake-v2"
    for c in db.execute(select(Chunk).where(Chunk.document_id == doc_id)).scalars():
        assert close(c.embedding, bag_of_words("v2marker " + passage_text(c.section, c.heading, c.text)))


def test_a_build_left_running_by_a_restart_is_failed_and_cleared(api, db, admin):
    _, headers = admin
    shared_label(api, headers)
    build = IndexBuild(id=uuid.uuid4(), status="running", model="fake-v2")
    db.add(build)
    db.flush()
    current = state(db)
    current.build_id, current.building_model = build.id, "fake-v2"
    first = chunks(db)[0]
    first.embedding_next = bag_of_words("half built")
    db.flush()

    assert recover_interrupted(db) == 1
    db.refresh(build)
    assert build.status == "failed" and "restarted" in (build.error or "")
    assert all(v is None for v in next_vectors(db))
    current = state(db)
    assert current.build_id is None and current.building_model is None
    assert current.live_model == "fake-bag-of-words"


def test_a_rebuild_needs_embeddings_set_up(api, db, admin):
    _, headers = admin
    api.app.dependency_overrides[get_rebuilder] = lambda: Rebuilder(
        sessions=lambda: nullcontext(db), embedder=None
    )
    assert rebuild(api, headers).status_code == 503


class HoldsLock:
    """A session level advisory lock held on a connection of its own, like another instance would."""

    def __init__(self, database, key):
        self.conn, self.key = database.connect(), key

    def __enter__(self):
        assert self.conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": self.key}).scalar()
        self.conn.commit()
        return self

    def __exit__(self, *exc):
        self.conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": self.key})
        self.conn.commit()
        self.conn.close()


def owner_lock_free(database) -> bool:
    with database.connect() as conn:
        free = bool(conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": OWNER_KEY}).scalar())
        if free:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": OWNER_KEY})
        conn.commit()
        return free


def running_build(db, *, half_built=True) -> IndexBuild:
    build = IndexBuild(id=uuid.uuid4(), status="running", model="fake-v2")
    db.add(build)
    db.flush()
    current = state(db)
    current.build_id, current.building_model = build.id, "fake-v2"
    db.flush()  # before chunks(), which expires every loaded object
    if half_built:
        chunks(db)[0].embedding_next = bag_of_words("half built")
    db.flush()
    return build


def test_the_build_holds_the_owner_lock_from_start_to_swap(api, db, admin, new_model, database, monkeypatch):
    _, headers = admin
    shared_label(api, headers)
    seen: list[bool] = []
    real = Rebuilder._embed_missing

    def watching(self, session, embedder):
        seen.append(owner_lock_free(database))
        return real(self, session, embedder)

    monkeypatch.setattr(Rebuilder, "_embed_missing", watching)
    assert owner_lock_free(database)
    assert rebuild(api, headers).status_code == 202
    assert seen and not any(seen)  # held during every batch and the swap
    assert owner_lock_free(database)  # and released after


def test_recovery_leaves_a_build_another_instance_owns(api, db, admin, database):
    _, headers = admin
    shared_label(api, headers)
    build = running_build(db)
    with HoldsLock(database, OWNER_KEY):
        assert recover_interrupted(db) == 0
    db.refresh(build)
    assert build.status == "running"
    assert state(db).build_id == build.id
    assert any(v is not None for v in next_vectors(db))
    assert recover_interrupted(db) == 1  # once the owner is gone, recovery clears it


def test_a_claim_is_refused_while_another_process_still_owns_a_build(api, db, admin, new_model, database):
    _, headers = admin
    shared_label(api, headers)
    with HoldsLock(database, OWNER_KEY):
        assert rebuild(api, headers).status_code == 409
    assert db.execute(select(IndexBuild)).first() is None


def test_the_claim_clears_next_vectors_left_by_an_earlier_build(api, db, admin, new_model):
    _, headers = admin
    shared_label(api, headers)
    first = chunks(db)[0]
    first.embedding_next = bag_of_words("left over from an old build")
    db.flush()
    assert rebuild(api, headers).status_code == 202
    first = next(c for c in chunks(db) if c.id == first.id)
    assert close(
        first.embedding, bag_of_words("v2marker " + passage_text(first.section, first.heading, first.text))
    )


def test_a_build_no_longer_current_at_the_swap_clears_what_it_wrote(api, db, admin, new_model, monkeypatch):
    _, headers = admin
    shared_label(api, headers)
    before = {c.id: list(c.embedding) for c in chunks(db)}
    locks: list[str] = []
    real = live.state

    def cancelled_before_the_swap(session, *, lock=None):
        row = real(session, lock=lock)
        if lock == "update":
            locks.append(lock)
            if len(locks) == 2:  # the swap's lock; the first is the claim
                row.build_id, row.building_model = None, None
        return row

    monkeypatch.setattr(index_module.live, "state", cancelled_before_the_swap)
    assert rebuild(api, headers).status_code == 202
    assert all(v is None for v in next_vectors(db))
    for c in chunks(db):
        assert close(c.embedding, before[c.id])
    assert state(db).live_model == "fake-bag-of-words"


def finished_build(db, *, model, hours_ago, status="finished", error=None) -> IndexBuild:
    at = datetime.now(UTC) - timedelta(hours=hours_ago)
    build = IndexBuild(
        id=uuid.uuid4(),
        status=status,
        model=model,
        started_at=at - timedelta(minutes=1),
        finished_at=at,
        total=1,
        done=1,
        error=error,
    )
    db.add(build)
    db.flush()
    return build


def test_a_rebuild_with_the_live_model_waits_24_hours(api, db, admin, new_model):
    _, headers = admin
    shared_label(api, headers)
    assert rebuild(api, headers).status_code == 202  # fake-v2 is now live
    info = api.get("/api/admin/index", headers=headers).json()
    assert info["model"] == "fake-v2" and info["cooldown_until"] is not None
    again = rebuild(api, headers)
    assert again.status_code == 409
    assert again.json()["error"] == "The index was rebuilt in the last 24 hours with the same model."
    build = db.execute(select(IndexBuild)).scalar_one()
    build.finished_at = datetime.now(UTC) - timedelta(hours=25)
    db.flush()
    assert api.get("/api/admin/index", headers=headers).json()["cooldown_until"] is None
    assert rebuild(api, headers).status_code == 202


def test_a_new_model_is_never_held_back_by_the_cooldown(api, db, admin, new_model):
    _, headers = admin
    shared_label(api, headers)  # fake-bag-of-words is live, a rebuild targets fake-v2
    finished_build(db, model="fake-bag-of-words", hours_ago=1)
    assert api.get("/api/admin/index", headers=headers).json()["cooldown_until"] is None
    assert rebuild(api, headers).status_code == 202


def test_the_panel_shows_the_last_failure_after_the_last_success(api, db, admin, new_model):
    _, headers = admin
    actor, _ = admin
    finished_build(db, model="fake-bag-of-words", hours_ago=5, status="failed", error="Older failure.")
    finished_build(db, model="fake-bag-of-words", hours_ago=3)
    assert api.get("/api/admin/index", headers=headers).json()["last_failed"] is None
    failed = finished_build(
        db, model="fake-v2", hours_ago=1, status="failed", error=index_module.EMBED_FAILED
    )
    failed.actor_id = actor.id
    db.flush()
    last_failed = api.get("/api/admin/index", headers=headers).json()["last_failed"]
    assert last_failed["error"] == index_module.EMBED_FAILED
    assert last_failed["actor"]["id"] == str(actor.id) and last_failed["finished_at"]
