"""Netops search index: what it is, and rebuilding it with the current EMBED_MODEL.

A rebuild runs one at a time, and the process running it holds a session level advisory lock (OWNER_KEY) on
its own connection for the whole build, so startup recovery on another instance can tell a live build from
one a dead process left behind (Postgres drops the lock with the connection). It re-embeds every passage
into chunks.embedding_next in batches while questions keep using chunks.embedding, then, in one
transaction holding the index_state row, embeds any passage still missing a next vector (documents
ingested during the build), moves embedding_next into embedding for every passage, clears embedding_next
and records the new live model. Ingests take the same row before inserting passages (ingest/pipeline.py),
so none can slip in between the last check and the swap. A failure, or a restart mid build, clears
embedding_next and leaves the live index exactly as it was; the claim also clears any embedding_next left
over, so a build only ever swaps in vectors it wrote itself.
"""

import math
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from fastapi import BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import Connection, func, select, text, update
from sqlalchemy.orm import Session

from cradle import audit
from cradle.admin import router
from cradle.admin.common import PersonRef, person_ref, reads_allowed
from cradle.auth.deps import admin_write_allowed, require_admin
from cradle.core.config import Settings, get_settings
from cradle.core.db import get_db, get_engine, session_factory
from cradle.core.logging import in_request_context, log
from cradle.embeddings import live
from cradle.embeddings.client import Embedder, EmbeddingError, get_embedder, passage_text
from cradle.models import EMBED_DIMENSIONS, Chunk, Document, IndexBuild, User

LOCK_KEY = 7_302_514_002  # transaction advisory lock taken while a rebuild is claimed
OWNER_KEY = 7_302_514_003  # session advisory lock held by the process running a build, for the whole build
COOLDOWN = timedelta(hours=24)  # between rebuilds with the model already live
BATCH = 64
SECONDS_PER_PASSAGE = 0.05  # estimate before any rebuild has been timed
SPLITTING = "One per label section, split at about 800 tokens"
SEARCH = "Meaning and exact words together, results merged"
RUNNING = "A rebuild is already running. Wait for it to finish."
NOT_SET_UP = "Embeddings are not set up yet, so the index cannot be rebuilt."
EMBED_FAILED = "The embedding provider failed, so the rebuild stopped. The current index is unchanged."
FAILED = "The rebuild stopped. The current index is unchanged."
RESTARTED = "The API restarted during the rebuild. The current index is unchanged."
COOLING_DOWN = "The index was rebuilt in the last 24 hours with the same model."


class LastRebuilt(BaseModel):
    finished_at: datetime
    seconds: int
    passages: int
    actor: PersonRef | None


class LastFailed(BaseModel):
    finished_at: datetime
    error: str  # one of the fixed messages above, never a provider's own text
    actor: PersonRef | None


class Running(BaseModel):
    started_at: datetime
    done: int
    total: int


class Estimate(BaseModel):
    seconds: int
    cost_usd: float


class IndexInfo(BaseModel):
    model: str  # the live model: the one the stored passages and every question use
    target_model: str  # what a rebuild embeds with (EMBED_MODEL)
    dimensions: int
    passages: int
    splitting: str
    search: str
    last_rebuilt: LastRebuilt | None
    last_failed: LastFailed | None  # the newest failed build after the last finished one
    running: Running | None
    estimate: Estimate
    cooldown_until: datetime | None  # a rebuild with target_model is refused until then (same model only)


def _last_finished(db: Session) -> IndexBuild | None:
    return db.execute(
        select(IndexBuild)
        .where(IndexBuild.status == "finished", IndexBuild.finished_at.is_not(None))
        .order_by(IndexBuild.finished_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def cooldown_until(db: Session, target_model: str, now: datetime) -> datetime | None:
    """A rebuild re-embedding with the model already live is allowed once a day; a new model at any time."""
    if live.state(db).live_model != target_model:
        return None
    last = _last_finished(db)
    if last is None or last.finished_at is None or last.finished_at + COOLDOWN <= now:
        return None
    return last.finished_at + COOLDOWN


def index_info(db: Session, settings: Settings, target_model: str) -> IndexInfo:
    state = live.state(db)
    passages, tokens = db.execute(
        select(func.count(Chunk.id), func.coalesce(func.sum(Chunk.token_count), 0))
    ).one()
    last = _last_finished(db)
    failed_query = select(IndexBuild).where(
        IndexBuild.status == "failed", IndexBuild.finished_at.is_not(None)
    )
    if last is not None and last.finished_at is not None:
        failed_query = failed_query.where(IndexBuild.finished_at > last.finished_at)
    failed = db.execute(failed_query.order_by(IndexBuild.finished_at.desc()).limit(1)).scalar_one_or_none()
    running = db.get(IndexBuild, state.build_id) if state.build_id else None
    rate = SECONDS_PER_PASSAGE
    last_seconds = 0
    if last is not None and last.finished_at is not None:
        last_seconds = max(0, round((last.finished_at - last.started_at).total_seconds()))
        if last.total:
            rate = last_seconds / last.total
    return IndexInfo(
        model=state.live_model or target_model,
        target_model=target_model,
        dimensions=EMBED_DIMENSIONS,
        passages=int(passages),
        splitting=SPLITTING,
        search=SEARCH,
        last_rebuilt=LastRebuilt(
            finished_at=last.finished_at,
            seconds=last_seconds,
            passages=last.total,
            actor=person_ref(db.get(User, last.actor_id)) if last.actor_id else None,
        )
        if last is not None and last.finished_at is not None
        else None,
        last_failed=LastFailed(
            finished_at=failed.finished_at,
            error=failed.error or FAILED,
            actor=person_ref(db.get(User, failed.actor_id)) if failed.actor_id else None,
        )
        if failed is not None and failed.finished_at is not None
        else None,
        running=Running(started_at=running.started_at, done=running.done, total=running.total)
        if running is not None
        else None,
        estimate=Estimate(
            seconds=math.ceil(int(passages) * rate),
            cost_usd=round(int(tokens) / 1_000_000 * settings.embed_usd_per_million_tokens, 4),
        ),
        cooldown_until=cooldown_until(db, target_model, _utcnow()),
    )


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _owner_connection() -> Connection:
    """A connection of its own, never a pooled session's: a session level lock lives as long as the
    connection that took it, and a Session hands its connection back to the pool at every commit."""
    return get_engine().connect()


def _try_lock(conn: Connection, key: int) -> bool:
    got = bool(conn.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": key}).scalar())
    conn.commit()  # end the transaction; the session level lock stays until unlocked or disconnected
    return got


def _unlock(conn: Connection, key: int) -> None:
    conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
    conn.commit()


@dataclass
class Rebuilder:
    sessions: Callable[[], AbstractContextManager[Session]]
    embedder: Embedder | None  # the configured one (EMBED_MODEL); the rebuild embeds with it
    now: Callable[[], datetime] = field(default=_utcnow)
    owner: Callable[[], Connection] = field(default=_owner_connection)

    def run(self, build_id: uuid.UUID) -> None:
        with self.owner() as conn:
            if not _try_lock(conn, OWNER_KEY):  # another process is running a build; this one cannot own it
                with self.sessions() as db:
                    self._fail(db, build_id, FAILED, reason="not_owner")
                return
            try:
                self._run(build_id)
            finally:
                _unlock(conn, OWNER_KEY)

    def _run(self, build_id: uuid.UUID) -> None:
        with self.sessions() as db:
            try:
                count = self._build(db, build_id)
            except EmbeddingError as exc:
                self._fail(db, build_id, EMBED_FAILED, reason=str(exc))
            except Exception as exc:
                log.exception("index.rebuild_crashed", build_id=str(build_id))
                self._fail(db, build_id, FAILED, reason=type(exc).__name__)
            else:
                log.info("index.rebuilt", build_id=str(build_id), passages=count)

    def _embed_missing(self, db: Session, embedder: Embedder) -> int:
        """One batch of passages with no next vector yet; returns how many were embedded."""
        rows = db.execute(
            select(Chunk.id, Chunk.section, Chunk.heading, Chunk.text)
            .where(Chunk.embedding_next.is_(None))
            .order_by(Chunk.id)
            .limit(BATCH)
        ).all()
        if not rows:
            return 0
        vectors = embedder.embed_documents([passage_text(r.section, r.heading, r.text) for r in rows])
        for row, vector in zip(rows, vectors, strict=True):
            db.execute(update(Chunk).where(Chunk.id == row.id).values(embedding_next=vector))
        return len(rows)

    def _build(self, db: Session, build_id: uuid.UUID) -> int:
        build = db.get(IndexBuild, build_id)
        if build is None or build.status != "running":
            return 0
        if self.embedder is None:
            raise EmbeddingError("not configured")
        embedder = live.resolve(build.model, self.embedder)
        build.total = db.execute(select(func.count(Chunk.id))).scalar_one()
        db.commit()
        while done := self._embed_missing(db, embedder):
            build.done = min(build.total, build.done + done)
            db.commit()  # each batch is its own transaction; questions keep using embedding meanwhile

        # The swap, in one transaction. Holding the state row stops new ingests inserting passages, so after
        # this loop every passage has a next vector, including any added during the build.
        state = live.state(db, lock="update")
        if state.build_id != build_id:  # no longer the current build; leave the live index alone
            if state.build_id is None:  # nothing else is building: clear the next vectors this build wrote
                db.execute(update(Chunk).where(Chunk.embedding_next.is_not(None)).values(embedding_next=None))
                db.commit()
            else:
                db.rollback()
            return 0
        while self._embed_missing(db, embedder):
            pass
        swapped = db.execute(select(func.count(Chunk.id))).scalar_one()
        db.execute(update(Chunk).values(embedding=Chunk.embedding_next, embedding_next=None))
        db.execute(update(Document).where(Document.status == "ready").values(embed_model=build.model))
        before = state.live_model
        state.live_model, state.building_model, state.build_id = build.model, None, None
        finished = self.now()
        build.status, build.finished_at, build.done, build.total = "finished", finished, swapped, swapped
        audit.record(
            db,
            "index.rebuild_finish",
            actor_id=build.actor_id,
            target_type="index",
            target_id=str(build.id),
            details={
                "model": build.model,
                "from": before,
                "passages": swapped,
                "seconds": max(0, round((finished - build.started_at).total_seconds())),
            },
        )
        db.commit()
        return int(swapped)

    def _fail(self, db: Session, build_id: uuid.UUID, message: str, *, reason: str) -> None:
        """Record the failure and clear every next vector; embedding is never touched."""
        db.rollback()
        state = live.state(db, lock="update")
        build = db.get(IndexBuild, build_id)
        if state.build_id == build_id:
            state.building_model, state.build_id = None, None
            db.execute(update(Chunk).where(Chunk.embedding_next.is_not(None)).values(embedding_next=None))
        if build is not None and build.status == "running":
            build.status, build.error, build.finished_at = "failed", message, self.now()
            audit.record(
                db,
                "index.rebuild_failed",
                actor_id=build.actor_id,
                target_type="index",
                target_id=str(build.id),
                reason=message,
                details={"model": build.model, "done": build.done, "total": build.total},
            )
        db.commit()
        log.warning("index.rebuild_failed", build_id=str(build_id), reason=reason)


def get_rebuilder() -> Rebuilder:
    """FastAPI dependency; tests replace it with one bound to the test session and a fake embedder."""
    return Rebuilder(sessions=session_factory(), embedder=get_embedder())


def recover_interrupted(db: Session, owner: Callable[[], Connection] = _owner_connection) -> int:
    """At startup: a build still marked running whose owner lock is free died with its process. Mark it
    failed and clear the half built next vectors, so the next rebuild starts clean. When another instance
    holds the owner lock its build is alive: leave everything alone. Returns the builds marked failed."""
    with owner() as conn:
        if not _try_lock(conn, OWNER_KEY):
            log.info("index.recover_skipped_build_owned")
            return 0
        try:
            return _recover(db)
        finally:
            _unlock(conn, OWNER_KEY)


def _recover(db: Session) -> int:
    state = live.state(db, lock="update")
    stuck = list(db.execute(select(IndexBuild).where(IndexBuild.status == "running").limit(100)).scalars())
    for build in stuck:
        build.status, build.error, build.finished_at = "failed", RESTARTED, _utcnow()
        audit.record(
            db,
            "index.rebuild_failed",
            actor_id=build.actor_id,
            target_type="index",
            target_id=str(build.id),
            reason=RESTARTED,
            details={"model": build.model, "done": build.done, "total": build.total},
        )
    state.building_model, state.build_id = None, None
    db.execute(update(Chunk).where(Chunk.embedding_next.is_not(None)).values(embedding_next=None))
    db.commit()
    return len(stuck)


class RebuildRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=300)


@router.get("/index")
def get_index(
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    rebuilder: Rebuilder = Depends(get_rebuilder),
) -> IndexInfo:
    reads_allowed(request, admin)
    target = rebuilder.embedder.model if rebuilder.embedder is not None else settings.embed_model
    return index_info(db, settings, target)


@router.post("/index/rebuild", status_code=202)
def rebuild_index(
    body: RebuildRequest,
    background: BackgroundTasks,
    admin: User = Depends(admin_write_allowed),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    rebuilder: Rebuilder = Depends(get_rebuilder),
) -> IndexInfo:
    if rebuilder.embedder is None:
        raise HTTPException(503, NOT_SET_UP)
    # Three guards. A plain read first: while a swap holds the row it still shows the running build, so a
    # request then answers 409 at once instead of waiting for the lock and starting a second build. The
    # advisory lock refuses a second claim racing this one, and the locked row is checked again.
    if live.state(db).build_id is not None:
        raise HTTPException(409, RUNNING)
    if not db.execute(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": LOCK_KEY}).scalar():
        raise HTTPException(409, RUNNING)
    state = live.state(db, lock="update")
    if state.build_id is not None:
        raise HTTPException(409, RUNNING)
    # A process still holding the owner lock is finishing a build (its swap or failure): wait for it.
    if not db.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": OWNER_KEY}).scalar():
        raise HTTPException(409, RUNNING)
    db.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": OWNER_KEY})
    model = rebuilder.embedder.model
    if cooldown_until(db, model, _utcnow()) is not None:
        raise HTTPException(409, COOLING_DOWN)
    # Start from nothing: next vectors left by any earlier build must never reach this one's swap.
    db.execute(update(Chunk).where(Chunk.embedding_next.is_not(None)).values(embedding_next=None))
    reason = body.reason.strip() if body.reason and body.reason.strip() else None
    build = IndexBuild(id=uuid.uuid4(), status="running", model=model, actor_id=admin.id, reason=reason)
    db.add(build)
    db.flush()
    state.building_model, state.build_id = model, build.id
    passages = db.execute(select(func.count(Chunk.id))).scalar_one()
    audit.record(
        db,
        "index.rebuild_start",
        actor_id=admin.id,
        target_type="index",
        target_id=str(build.id),
        reason=reason,
        details={"model": model, "from": state.live_model, "passages": int(passages)},
    )
    db.commit()
    background.add_task(in_request_context(rebuilder.run), build.id)  # runs after the response is sent
    return index_info(db, settings, model)
