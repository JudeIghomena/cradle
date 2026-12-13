"""The ingestion job: stored file to searchable passages.

Runs as a FastAPI background task after the upload response, in its own database session. The document
moves uploaded, processing, then ready or failed; a failure stores a message the user can act on and the
full error in the logs only. While it runs the document records its progress (pages_done after parsing,
then after each embedding batch), which the library shows as "Reading page X of Y". One API replica in
this deployment, so in process tasks are enough (Security.md, accepted risk); a queue replaces
them before scaling out.
"""

import uuid
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from fastapi import Depends
from sqlalchemy import ColumnElement, delete, func, update
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import ObjectDeletedError, StaleDataError

from cradle.core.config import get_settings
from cradle.core.db import session_factory
from cradle.core.logging import log
from cradle.embeddings import live
from cradle.embeddings.client import Embedder, EmbeddingError, get_embedder, passage_text
from cradle.ingest.chunk import ChunkDraft, chunk_document
from cradle.ingest.injection import looks_like_instructions
from cradle.ingest.parse import lines_for
from cradle.models import Chunk, Document
from cradle.storage import ObjectStore, get_store

NO_TEXT = "No text could be read from this file. Scanned PDFs are not supported yet."
TOO_LONG = "This document is too long to search ({limit} passages at most). Split it into smaller files."
NOT_SET_UP = "Processing is not set up yet. Delete the file and add it again later."
EMBED_FAILED = "The search index could not be built. Delete the file and add it again."
FAILED = "This file could not be processed. Delete it and add it again."
RESTARTED = "Reading stopped when the server restarted. Reprocess to try again."
RESTARTED_QUEUED = "Adding stopped when the server restarted. Reprocess to try again."
# A document still uploaded or processing this long after reading started (or, if it never started, after
# it was added) was left behind by a restart: in process tasks do not survive one.
STALE_AFTER = timedelta(minutes=15)
# A queued label (a bulk DailyMed import had not reached it) is left behind by a restart in the same way.
LEFT_STATUSES = ("queued", "uploaded", "processing")
# Passages per embedding call from the pipeline. Small enough that a label reports progress several times;
# the embedder still splits further by its provider's own limits.
EMBED_BATCH = 16


def _utcnow() -> datetime:
    return datetime.now(UTC)


def section_count(drafts: Sequence[ChunkDraft]) -> int:
    """Distinct headed sections, as stored on the chunks (heading capped at 300). Migration 0006 backfills
    ready documents with the same count in SQL."""
    return len({(d.section, d.heading[:300]) for d in drafts if d.heading})


def stale(now: datetime) -> ColumnElement[bool]:
    """Queued, uploaded or processing, and reading started (or, never started, the row was added)
    STALE_AFTER ago."""
    started = func.coalesce(Document.processing_started_at, Document.created_at)
    left: ColumnElement[bool] = Document.status.in_(LEFT_STATUSES) & (started < now - STALE_AFTER)
    return left


def is_stale(doc: Document, now: datetime) -> bool:
    started = doc.processing_started_at or doc.created_at
    return doc.status in LEFT_STATUSES and started is not None and started < now - STALE_AFTER


def fail_stale(db: Session, now: datetime | None = None) -> int:
    """At startup: every document (shared or a person's) a restart left mid reading is marked failed, so its
    library shows the failure and it can be reprocessed or added again. Every queued label fails too,
    whatever its age: the bulk import worker that would reach it ran in the process that stopped.
    Returns how many."""
    when = now or _utcnow()
    queued = db.execute(
        update(Document)
        .where(Document.status == "queued")
        .values(status="failed", error=RESTARTED_QUEUED, pages_done=None)
        .execution_options(synchronize_session=False)
    )
    result = db.execute(
        update(Document)
        .where(stale(when))
        .values(status="failed", error=RESTARTED, pages_done=None)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return int(getattr(queued, "rowcount", 0) or 0) + int(getattr(result, "rowcount", 0) or 0)


class _Refused(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass
class Ingestor:
    sessions: Callable[[], AbstractContextManager[Session]]
    store: ObjectStore
    embedder: Embedder | None
    now: Callable[[], datetime] = field(default=_utcnow)

    def run(self, document_id: uuid.UUID) -> None:
        with self.sessions() as db:
            doc = db.get(Document, document_id)
            if doc is None:  # deleted before the job started
                return
            doc.status, doc.error = "processing", None
            # processing_started_at marks when reading started (the stale rule, wall clock) until parsing
            # finishes, when it is set again from self.now() for the estimate.
            doc.pages_done, doc.processing_started_at, doc.section_count = None, _utcnow(), None
            db.commit()
            try:
                count = self._index(db, doc)
            except (StaleDataError, ObjectDeletedError):  # the document was deleted while it was being read
                db.rollback()
                log.info("ingest.document_gone", document_id=str(document_id))
            except _Refused as exc:
                self._fail(db, doc, exc.message, reason=exc.message)
            except EmbeddingError as exc:
                self._fail(db, doc, EMBED_FAILED, reason=str(exc))
            except Exception as exc:
                log.exception("ingest.crashed", document_id=str(document_id))
                self._fail(db, doc, FAILED, reason=type(exc).__name__)
            else:
                log.info("ingest.ready", document_id=str(document_id), chunks=count)

    def _index(self, db: Session, doc: Document) -> int:
        if self.embedder is None:
            raise _Refused(NOT_SET_UP)
        drafts = chunk_document(lines_for(self.store.get(doc.r2_key), doc.mime_type))
        if not drafts:
            raise _Refused(NO_TEXT)
        limit = get_settings().chunks_per_document
        if len(drafts) > limit:  # bounds the paid embedding calls and storage one upload can cause
            raise _Refused(TOO_LONG.format(limit=limit))
        # Embed with the model the stored passages use (embeddings/live.py), and, while a rebuild runs,
        # also with the model it builds, so the new passages are ready on both sides of the swap.
        seen = live.state(db)
        embedder = live.resolve(seen.live_model, self.embedder)
        building = seen.building_model
        next_embedder = (
            live.resolve(building, self.embedder) if building and building != embedder.model else None
        )
        # Parsed. The estimate is timed from here, so download and parsing never inflate it; seconds_left
        # stays unknown until the first batch is embedded.
        doc.pages_done, doc.processing_started_at = 0, self.now()
        db.commit()
        texts = [passage_text(d.section, d.heading, d.text) for d in drafts]
        vectors: dict[str, list[list[float]]] = {embedder.model: []}
        if next_embedder is not None:
            vectors[next_embedder.model] = []
        reached = 0
        for start in range(0, len(drafts), EMBED_BATCH):
            group = texts[start : start + EMBED_BATCH]
            vectors[embedder.model].extend(embedder.embed_documents(group))
            if next_embedder is not None:
                vectors[next_embedder.model].extend(next_embedder.embed_documents(group))
            reached = max(reached, *(d.page_end for d in drafts[start : start + EMBED_BATCH]))
            doc.pages_done = self._pages_done(doc, reached, last=start + EMBED_BATCH >= len(drafts))
            db.commit()
        # The index_state row lock orders this insert against a rebuild's swap, which takes the same row
        # FOR UPDATE: the state is read again here, so a swap that finished meanwhile is honoured. The first
        # ingest on an empty index records its model, so it takes the row for update.
        state = live.state(db, lock="update" if seen.live_model is None else "share")
        model = state.live_model or embedder.model
        if model not in vectors:  # the live model changed since embedding and is not one we have
            vectors[model] = live.resolve(model, self.embedder).embed_documents(texts)
        if state.live_model is None:
            state.live_model = model
        nexts: list[list[float]] | list[None] = vectors.get(state.building_model or "") or [None] * len(
            drafts
        )
        db.execute(delete(Chunk).where(Chunk.document_id == doc.id))  # a rerun replaces, never duplicates
        db.add_all(
            Chunk(
                document_id=doc.id,
                ordinal=d.ordinal,
                section=d.section,
                heading=d.heading[:300] if d.heading else None,
                page_start=d.page_start,
                page_end=d.page_end,
                text=d.text,
                token_count=d.token_count,
                embedding=vector,
                embedding_next=following,
                instruction_like=looks_like_instructions(f"{d.heading or ''}\n{d.text}"),
            )
            for d, vector, following in zip(drafts, vectors[model], nexts, strict=True)
        )
        doc.status, doc.embed_model, doc.section_count = "ready", model, section_count(drafts)
        db.commit()
        return len(drafts)

    @staticmethod
    def _pages_done(doc: Document, reached: int, *, last: bool) -> int:
        """Pages covered by the passages embedded so far. A PDF reaches its page count with the last batch
        (its final pages may hold only images); text files have no page count and stay at their one page."""
        if doc.page_count is None:
            return reached
        return doc.page_count if last else min(reached, doc.page_count)

    def _fail(self, db: Session, doc: Document, message: str, *, reason: str) -> None:
        identity = sa_inspect(doc).identity  # read without a refresh, which a deleted row would fail
        document_id = identity[0] if identity else None
        db.rollback()
        try:
            doc.status, doc.error = "failed", message
            db.commit()
        except (StaleDataError, ObjectDeletedError):  # deleted while it was being read: nothing to mark
            db.rollback()
            log.info("ingest.document_gone", document_id=str(document_id))
            return
        log.warning("ingest.failed", document_id=str(document_id), reason=reason)


def get_ingestor(store: ObjectStore = Depends(get_store)) -> Ingestor:
    """FastAPI dependency; tests replace it with one bound to the test session and a fake embedder."""
    return Ingestor(sessions=session_factory(), store=store, embedder=get_embedder())
