"""Hybrid retrieval (Architecture.md section 5.4).

Two legs in Postgres, each limited to passages the user may see: vector (cosine on the HNSW index) and
keyword (websearch_to_tsquery ranked by ts_rank_cd). Reciprocal Rank Fusion merges them by rank alone,
so the two scores never need calibrating against each other. RRF cannot tell whether anything is
relevant, so the relevance floor reads the raw signals: the best cosine similarity, or a keyword match.
"""

import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from cradle.models import Chunk, Document, User

LEG_LIMIT = 20
TOP_K = 6
RRF_K = 60


@dataclass(frozen=True)
class Passage:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    section: str | None
    heading: str | None
    page_start: int
    page_end: int
    text: str
    score: float  # fused RRF score
    similarity: float | None  # cosine similarity, when the vector leg found it
    keyword_rank: int | None  # position in the keyword leg, 1 based


@dataclass(frozen=True)
class Retrieval:
    passages: list[Passage]
    relevant: bool  # False means refuse without calling the model
    latency_ms: int


def _searchable(user: User, document_ids: Sequence[uuid.UUID] | None) -> ColumnElement[bool]:
    """Ready documents the user may see; optionally only the ones they picked."""
    rule = and_(
        Document.status == "ready",
        or_(Document.owner_id == user.id, Document.visibility == "shared"),
    )
    if document_ids is not None:
        rule = and_(rule, Document.id.in_(list(document_ids)))
    return rule


def rrf(legs: Sequence[Sequence[uuid.UUID]], k: int = RRF_K) -> dict[uuid.UUID, float]:
    scores: dict[uuid.UUID, float] = {}
    for leg in legs:
        for position, chunk_id in enumerate(leg, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + position)
    return scores


def retrieve(
    db: Session,
    user: User,
    query: str,
    query_vector: Sequence[float],
    *,
    min_similarity: float,
    document_ids: Sequence[uuid.UUID] | None = None,
    top_k: int = TOP_K,
) -> Retrieval:
    started = time.perf_counter()
    if document_ids is not None and not document_ids:
        return Retrieval([], False, 0)
    visible = _searchable(user, document_ids)

    # Without this the HNSW scan stops after ef_search candidates and the visibility filter can leave
    # fewer than LEG_LIMIT rows (pgvector 0.8 iterative scans). Scoped to this transaction only.
    db.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    distance = Chunk.embedding.cosine_distance(list(query_vector))
    vector_rows = db.execute(
        select(Chunk.id, (1 - distance).label("similarity"))
        .join(Document, Document.id == Chunk.document_id)
        .where(visible)
        .order_by(distance)
        .limit(LEG_LIMIT)
    ).all()
    # relaxed_order may return near neighbours slightly out of order.
    vector_rows = sorted(vector_rows, key=lambda row: row.similarity, reverse=True)

    tsquery = func.websearch_to_tsquery("english", query)
    keyword_ids = list(
        db.execute(
            select(Chunk.id)
            .join(Document, Document.id == Chunk.document_id)
            .where(visible, Chunk.tsv.op("@@")(tsquery))
            .order_by(func.ts_rank_cd(Chunk.tsv, tsquery).desc(), Chunk.id)
            .limit(LEG_LIMIT)
        ).scalars()
    )

    similarity = {row.id: float(row.similarity) for row in vector_rows}
    keyword_rank = {chunk_id: n for n, chunk_id in enumerate(keyword_ids, start=1)}
    fused = rrf([[row.id for row in vector_rows], keyword_ids])
    best = sorted(fused, key=lambda chunk_id: (-fused[chunk_id], str(chunk_id)))[:top_k]
    relevant = bool(keyword_ids) or any(s >= min_similarity for s in similarity.values())

    rows = {
        row.Chunk.id: row
        for row in db.execute(
            select(Chunk, Document.title)
            .join(Document, Document.id == Chunk.document_id)
            .where(Chunk.id.in_(best), visible)  # every read carries the rule, not only the searches
        )
    }
    passages = [
        Passage(
            chunk_id=chunk_id,
            document_id=rows[chunk_id].Chunk.document_id,
            document_title=rows[chunk_id].title,
            section=rows[chunk_id].Chunk.section,
            heading=rows[chunk_id].Chunk.heading,
            page_start=rows[chunk_id].Chunk.page_start,
            page_end=rows[chunk_id].Chunk.page_end,
            text=rows[chunk_id].Chunk.text,
            score=fused[chunk_id],
            similarity=similarity.get(chunk_id),
            keyword_rank=keyword_rank.get(chunk_id),
        )
        for chunk_id in best
    ]
    return Retrieval(passages, relevant, round((time.perf_counter() - started) * 1000))
