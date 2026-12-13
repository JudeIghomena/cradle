"""Hybrid retrieval (Architecture.md section 5.4).

Two legs in Postgres, each limited to passages the user may see: vector (cosine on the HNSW index) and
keyword (websearch_to_tsquery ranked by ts_rank_cd). Reciprocal Rank Fusion merges them by rank alone,
so the two scores never need calibrating against each other. RRF cannot tell whether anything is
relevant, so the relevance floor reads the raw signals: the best cosine similarity, or a keyword match whose
own cosine similarity clears a lower keyword floor (a passage stuffed with drug names but about something
else does not ride along on every question, Janus finding 5). No document fills more than PER_DOCUMENT of
the passages while another document has candidates.

The vector leg is exact (every visible passage is compared) while the caller can see at most
EXACT_SCAN_LIMIT passages, which is every library today. The HNSW index serves only larger ones. An
approximate scan filters visibility after the index, and pgvector stops an iterative scan after
hnsw.max_scan_tuples entries or work_mem: with many passages the caller cannot see (other people's, or
rows deleted and not yet vacuumed) it could return none of the caller's own and miss a strong match. That
was the intermittent failure of the strong vector match test: rolled back test data left thousands of
dead index entries, and whether the planner used the index depended on when autovacuum and autoanalyze ran.
"""

import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from cradle.documents.access import searchable
from cradle.models import Chunk, Document, User

LEG_LIMIT = 20
TOP_K = 6
RRF_K = 60
PER_DOCUMENT = 3
EXACT_SCAN_LIMIT = 20_000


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
    instruction_like: bool = False  # the text looks like instructions to a model (ingest/injection.py)
    shared: bool = False  # a shared label from the library, not the person's own upload


@dataclass(frozen=True)
class Retrieval:
    passages: list[Passage]
    relevant: bool  # False means refuse without calling the model
    latency_ms: int
    keyword: int = 0  # rows the keyword leg found, before fusion
    meaning: int = 0  # vector rows at or above the relevance floor, before fusion


def rrf(legs: Sequence[Sequence[uuid.UUID]], k: int = RRF_K) -> dict[uuid.UUID, float]:
    scores: dict[uuid.UUID, float] = {}
    for leg in legs:
        for position, chunk_id in enumerate(leg, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + position)
    return scores


def pick(
    ordered: Sequence[uuid.UUID], document_of: dict[uuid.UUID, uuid.UUID], top_k: int
) -> list[uuid.UUID]:
    """The best top_k in order, at most PER_DOCUMENT from one document; slots no other document can fill
    go to the next best passages, so a person with one document still gets top_k."""
    chosen: list[uuid.UUID] = []
    per: dict[uuid.UUID, int] = {}
    for chunk_id in ordered:
        if len(chosen) == top_k:
            break
        if per.get(document_of[chunk_id], 0) < PER_DOCUMENT:
            chosen.append(chunk_id)
            per[document_of[chunk_id]] = per.get(document_of[chunk_id], 0) + 1
    for chunk_id in ordered:
        if len(chosen) == top_k:
            break
        if chunk_id not in chosen:
            chosen.append(chunk_id)
    return sorted(chosen, key=list(ordered).index)


def retrieve(
    db: Session,
    user: User,
    query: str,
    query_vector: Sequence[float],
    *,
    min_similarity: float,
    min_keyword_similarity: float = 0.0,
    document_ids: Sequence[uuid.UUID] | None = None,
    top_k: int = TOP_K,
) -> Retrieval:
    started = time.perf_counter()
    if document_ids is not None and not document_ids:
        return Retrieval([], False, 0)
    visible = searchable(user, document_ids)

    distance = Chunk.embedding.cosine_distance(list(query_vector))
    visible_count = db.execute(
        select(func.count(Chunk.id)).join(Document, Document.id == Chunk.document_id).where(visible).limit(1)
    ).scalar_one()
    if visible_count <= EXACT_SCAN_LIMIT:
        # "+ 0" is an expression the HNSW index cannot serve, so every visible passage is compared; the id
        # breaks ties so equal distances always come back in the same order.
        orders: tuple[Any, ...] = (distance + 0, Chunk.id)
    else:
        # Without this the HNSW scan stops after ef_search candidates and the visibility filter can leave
        # fewer than LEG_LIMIT rows (pgvector 0.8 iterative scans). Scoped to this transaction only.
        db.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
        orders = (distance,)  # a second sort key would stop the index serving the order
    vector_rows = db.execute(
        select(Chunk.id, (1 - distance).label("similarity"))
        .join(Document, Document.id == Chunk.document_id)
        .where(visible)
        .order_by(*orders)
        .limit(LEG_LIMIT)
    ).all()
    # relaxed_order may return near neighbours slightly out of order.
    vector_rows = sorted(vector_rows, key=lambda row: (-row.similarity, str(row.id)))

    tsquery = func.websearch_to_tsquery("english", query)
    keyword_rows = db.execute(
        select(Chunk.id, (1 - distance).label("similarity"))
        .join(Document, Document.id == Chunk.document_id)
        .where(visible, Chunk.tsv.op("@@")(tsquery))
        .order_by(func.ts_rank_cd(Chunk.tsv, tsquery).desc(), Chunk.id)
        .limit(LEG_LIMIT)
    ).all()
    # A keyword match counts only when its meaning is at least loosely related to the question.
    keyword_ids = [row.id for row in keyword_rows if float(row.similarity) >= min_keyword_similarity]

    similarity = {row.id: float(row.similarity) for row in vector_rows}
    keyword_rank = {chunk_id: n for n, chunk_id in enumerate(keyword_ids, start=1)}
    fused = rrf([[row.id for row in vector_rows], keyword_ids])
    ordered = sorted(fused, key=lambda chunk_id: (-fused[chunk_id], str(chunk_id)))
    relevant = bool(keyword_ids) or any(s >= min_similarity for s in similarity.values())
    owners: dict[uuid.UUID, uuid.UUID] = {
        row.id: row.document_id
        for row in db.execute(
            select(Chunk.id, Chunk.document_id).where(Chunk.id.in_(ordered)).limit(len(ordered) or 1)
        )
    }
    best = pick([c for c in ordered if c in owners], owners, top_k)

    rows = {
        row.Chunk.id: row
        for row in db.execute(
            select(Chunk, Document.title, Document.visibility)
            .join(Document, Document.id == Chunk.document_id)
            .where(Chunk.id.in_(best), visible)  # every read carries the rule, not only the searches
            .limit(top_k)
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
            instruction_like=rows[chunk_id].Chunk.instruction_like,
            shared=rows[chunk_id].visibility == "shared",
        )
        for chunk_id in best
        if chunk_id in rows
    ]
    return Retrieval(
        passages,
        relevant,
        round((time.perf_counter() - started) * 1000),
        keyword=len(keyword_ids),
        meaning=sum(1 for s in similarity.values() if s >= min_similarity),
    )
