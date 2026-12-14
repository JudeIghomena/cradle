"""Retrieval eval (Implementation.md 2.8): hit rate at 5, mean reciprocal rank, and the relevance floor.

The five demo labels are chunked with the real chunker; chunk and query vectors come from a committed file
made once with Voyage (python -m evals.embed), so CI needs no API key. A vector is used only if the text it
was made from is unchanged (a hash is stored with it); a changed chunker or question fails loudly instead of
measuring stale vectors.

Print the report (it runs against the local test database and is rolled back):
    uv run pytest tests/test_retrieval_eval.py -s
"""

import gzip
import hashlib
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from cradle.core.config import Settings
from cradle.embeddings.client import passage_text
from cradle.ingest.chunk import ChunkDraft, chunk_document
from cradle.ingest.parse import pdf_lines
from cradle.models import Chunk, Document, User
from cradle.retrieval.search import Passage, retrieve

ROOT = Path(__file__).resolve().parents[2] / "eval"
LABELS = ROOT / "labels"
QUESTIONS = ROOT / "retrieval" / "questions.json"
VECTORS = ROOT / "retrieval" / "vectors.json.gz"
HIT_AT = 5
FLOORS = (0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5, 0.55, 0.6)

# CI fails below these. First Voyage run (2026-12-12, voyage-4): hit rate 1.000, MRR 0.803. The minimums
# leave room for two misses, not for a real regression.
MIN_HIT_RATE = 0.92
MIN_MRR = 0.75
MIN_OUT_OF_SCOPE_REFUSED = 1.0
MIN_IN_SCOPE_KEPT = 1.0
KEYWORD_FLOOR: float = Settings.model_fields["retrieval_keyword_min_similarity"].default


class StaleVectors(RuntimeError):
    """The committed vectors no longer match the chunks or questions. Rerun python -m evals.embed."""


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


@cache
def questions() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(QUESTIONS.read_text())
    return data


def labels() -> list[str]:
    return sorted({q["document"] for q in questions()["questions"]})


@cache
def drafts(name: str) -> tuple[ChunkDraft, ...]:
    return tuple(chunk_document(pdf_lines((LABELS / f"{name}.pdf").read_bytes())))


def chunk_key(name: str, draft: ChunkDraft) -> str:
    return f"{name}:{draft.ordinal}"


def chunk_input(draft: ChunkDraft) -> str:
    """Exactly what ingestion embeds for this chunk."""
    return passage_text(draft.section, draft.heading, draft.text)


def all_queries() -> list[dict[str, Any]]:
    return [*questions()["questions"], *questions()["out_of_scope"]]


@cache
def vectors() -> dict[str, Any]:
    if not VECTORS.exists():
        raise StaleVectors(f"{VECTORS.name} is missing. Run: uv run python -m evals.embed")
    data: dict[str, Any] = json.loads(gzip.decompress(VECTORS.read_bytes()))
    return data


def vector_for(kind: str, key: str, text: str) -> list[float]:
    entry = vectors()[kind].get(key)
    if entry is None or entry["sha"] != digest(text):
        raise StaleVectors(f"No current vector for {kind} {key}. Run: uv run python -m evals.embed")
    values: list[float] = entry["v"]
    return values


def seed(db: Session) -> User:
    """One user owning the five labels, chunked for real, with the committed vectors."""
    user = User(
        google_sub=f"eval-{uuid.uuid4()}", email=f"eval-{uuid.uuid4().hex[:8]}@example.com", kind="user"
    )
    db.add(user)
    db.flush()
    for name in labels():
        doc = Document(
            owner_id=user.id,
            visibility="private",
            title=name.capitalize(),
            filename=f"{name}.pdf",
            r2_key=f"eval/{name}",
            mime_type="application/pdf",
            size_bytes=1,
            status="ready",
        )
        db.add(doc)
        db.flush()
        db.add_all(
            Chunk(
                document_id=doc.id,
                ordinal=d.ordinal,
                section=d.section,
                heading=d.heading,
                page_start=d.page_start,
                page_end=d.page_end,
                text=d.text,
                token_count=d.token_count,
                embedding=vector_for("chunks", chunk_key(name, d), chunk_input(d)),
            )
            for d in drafts(name)
        )
    db.flush()
    return user


def _label(p: Passage) -> str:
    return p.section or p.heading or ""


@dataclass
class QuestionResult:
    id: str
    rank: int | None  # 1 based position of the first expected passage, None if not in the results
    top: list[str]  # document:section of each passage returned


@dataclass
class Report:
    hit_rate: float
    mrr: float
    results: list[QuestionResult]
    floors: dict[float, tuple[float, float]]  # floor -> (in scope kept, out of scope refused)

    def misses(self) -> list[QuestionResult]:
        return [r for r in self.results if r.rank is None or r.rank > HIT_AT]


def run(db: Session, user: User, floors: Sequence[float] = FLOORS) -> Report:
    # The shipped keyword floor (tests lower the setting for the fake embedder; the eval uses real vectors).
    keyword_floor = KEYWORD_FLOOR
    results = []
    for q in questions()["questions"]:
        found = retrieve(
            db,
            user,
            q["question"],
            vector_for("queries", q["id"], q["question"]),
            min_similarity=0,
            min_keyword_similarity=keyword_floor,
        )
        rank = next(
            (
                n
                for n, p in enumerate(found.passages, start=1)
                if p.document_title.lower() == q["document"] and _label(p) in q["sections"]
            ),
            None,
        )
        top = [f"{p.document_title.lower()}:{_label(p)}" for p in found.passages]
        results.append(QuestionResult(q["id"], rank, top))
    hits = sum(1 for r in results if r.rank is not None and r.rank <= HIT_AT)
    mrr = sum(1 / r.rank for r in results if r.rank is not None) / len(results)

    sweep = {}
    for floor in floors:
        kept = [
            retrieve(
                db,
                user,
                q["question"],
                vector_for("queries", q["id"], q["question"]),
                min_similarity=floor,
                min_keyword_similarity=keyword_floor,
            )
            for q in questions()["questions"]
        ]
        refused = [
            retrieve(
                db,
                user,
                q["question"],
                vector_for("queries", q["id"], q["question"]),
                min_similarity=floor,
                min_keyword_similarity=keyword_floor,
            )
            for q in questions()["out_of_scope"]
        ]
        sweep[floor] = (
            sum(r.relevant for r in kept) / len(kept),
            sum(not r.relevant for r in refused) / len(refused),
        )
    return Report(hits / len(results), mrr, results, sweep)


def render(report: Report, chosen_floor: float) -> str:
    lines = [
        f"hit rate at {HIT_AT}: {report.hit_rate:.3f} (minimum {MIN_HIT_RATE})",
        f"mean reciprocal rank: {report.mrr:.3f} (minimum {MIN_MRR})",
        f"keyword floor: {KEYWORD_FLOOR}",
        "",
        "floor  in scope kept  out of scope refused",
    ]
    for floor, (kept, refused) in report.floors.items():
        mark = "  <- RETRIEVAL_MIN_SIMILARITY" if abs(floor - chosen_floor) < 1e-9 else ""
        lines.append(f"{floor:<6} {kept:<14.2f} {refused:.2f}{mark}")
    if report.misses():
        lines += ["", "misses (expected section not in the top 5):"]
        lines += [f"  {r.id}: rank {r.rank}, got {', '.join(r.top[:HIT_AT])}" for r in report.misses()]
    return "\n".join(lines)
