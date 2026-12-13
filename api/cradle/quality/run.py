"""One answer evaluation run (4.5), executed by one background worker.

First a pre check that costs nothing: every gold set id must be a shared, ready DailyMed label, and every
in scope question must have at least one of its numbered sections in its label. Then, per question in
order, exactly what chat does: the chat's embedder (the live index model), retrieval with the chat's
thresholds scoped to the gold labels, and the answer model, with the stream read to the end. Answered in
scope questions then go to the independent judge. No transaction is held during a paid call. Passing the
pre check is written to the row at once (metrics.prechecked, kept by every later write) so the hourly limit
counts the run even if it crashes on its first question. Every progress write also moves heartbeat_at. The
spend cap is checked before each question (projected with the last question's cost) and again after it.
The row is written only while it is still 'running', so a run marked stopped (by startup recovery, the 10
minute heartbeat rule or the 30 minute rule) is never overwritten by a late worker.
"""

import time
import uuid
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from cradle.answer.claude import Answerer, AnswerFailed, RefusalStream
from cradle.core.config import Settings
from cradle.core.logging import log
from cradle.embeddings import live
from cradle.embeddings.client import Embedder
from cradle.models import Chunk, Document, EvalRun
from cradle.quality.gold import GoldQuestion, GoldSet, is_numbered, section_matches
from cradle.quality.judge import Judge, JudgeUnavailable
from cradle.retrieval.search import Passage, retrieve

KIND = "answer"
DAILYMED = "dailymed"
STALE_AFTER = timedelta(minutes=30)  # upper bound for any run
QUIET_AFTER = timedelta(minutes=10)  # no progress written for this long: the worker is gone
GOLD_MISMATCH = "The gold set does not match the library"
SPEND_LIMIT = "The run stopped at its spending limit."
JUDGE_REFUSED = "The judge model refused the request. Check EVAL_JUDGE_MODEL and the OpenAI key."
STOPPED = "The run stopped before it finished"
CRASHED = "The run stopped because of an error."
Outcome = Literal["answered", "refused", "error"]


class GoldInfo(BaseModel):
    name: str
    version: int
    count: int


class Targets(BaseModel):
    faithful: float
    relevant: float
    citations_correct: float
    refusals_correct: float
    answered_in_scope: float


class Metrics(BaseModel):
    """The stored shape of a finished (or stopped) answer run; every number is rounded."""

    faithful: float | None
    relevant: float | None
    citations_correct: float | None
    refusals_correct: float | None
    answered_in_scope: float | None
    questions: int
    answered: int
    judge_errors: int
    cost_usd: float
    duration_s: float
    gold: GoldInfo
    answer_model: str | None
    judge_model: str | None
    result: Literal["passed", "below_target"] | None
    problems: list[str]
    prechecked: bool = False  # passed the free pre check: the run uses up the hourly start


@dataclass
class Scored:
    """What one gold question produced."""

    id: str
    in_scope: bool
    outcome: Outcome
    cited_expected: bool = False
    faithful: float | None = None
    relevant: float | None = None
    judge_error: bool = False


def _mean(values: Sequence[float]) -> float | None:
    return round(sum(values) / len(values), 4) if values else None


def _share(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def targets(settings: Settings) -> Targets:
    return Targets(
        faithful=settings.eval_target_faithful,
        relevant=settings.eval_target_relevant,
        citations_correct=settings.eval_target_citations_correct,
        refusals_correct=settings.eval_target_refusals_correct,
        answered_in_scope=settings.eval_target_answered_in_scope,
    )


def summarize(
    scored: Sequence[Scored],
    gold: GoldSet,
    *,
    cost_usd: float,
    duration_s: float,
    answer_model: str | None,
    judge_model: str | None,
    goal: Targets | None,
    problems: Sequence[str] = (),
    prechecked: bool = False,
) -> Metrics:
    """The run's metrics. goal None (a stopped run) leaves result null."""
    in_scope = [s for s in scored if s.in_scope]
    answered = [s for s in in_scope if s.outcome == "answered"]
    out = [s for s in scored if not s.in_scope]
    faithful = _mean([s.faithful for s in answered if s.faithful is not None])
    relevant = _mean([s.relevant for s in answered if s.relevant is not None])
    citations = _share(sum(s.cited_expected for s in answered), len(answered))
    refusals = _share(sum(s.outcome == "refused" for s in out), len(gold.out_of_scope))
    answered_share = _share(len(answered), len(gold.questions))
    result: Literal["passed", "below_target"] | None = None
    if goal is not None:
        pairs = (
            (faithful, goal.faithful),
            (relevant, goal.relevant),
            (citations, goal.citations_correct),
            (refusals, goal.refusals_correct),
            (answered_share, goal.answered_in_scope),
        )
        result = "passed" if all(v is not None and v >= t for v, t in pairs) else "below_target"
    return Metrics(
        faithful=faithful,
        relevant=relevant,
        citations_correct=citations,
        refusals_correct=refusals,
        answered_in_scope=answered_share,
        questions=gold.count,
        answered=sum(s.outcome == "answered" for s in scored),
        judge_errors=sum(s.judge_error for s in scored),
        cost_usd=round(cost_usd, 4),
        duration_s=round(duration_s, 1),
        gold=GoldInfo(name=gold.name, version=gold.version, count=gold.count),
        answer_model=answer_model,
        judge_model=judge_model,
        result=result,
        problems=list(problems),
        prechecked=prechecked,
    )


def gold_documents(db: Session, gold: GoldSet) -> dict[str, uuid.UUID]:
    """Set id -> the shared, ready DailyMed label with that set id (the first one, by age)."""
    rows = db.execute(
        select(Document.source_ref, Document.id)
        .where(
            Document.visibility == "shared",
            Document.status == "ready",
            Document.source_kind == DAILYMED,
            Document.source_ref.in_(gold.set_ids),
        )
        .order_by(Document.created_at, Document.id)
        .limit(100)
    ).all()
    found: dict[str, uuid.UUID] = {}
    for set_id, document_id in rows:
        if set_id is not None:
            found.setdefault(set_id, document_id)
    return found


def precheck(db: Session, gold: GoldSet) -> tuple[dict[str, uuid.UUID], list[str]]:
    """The gold labels, and what does not match (missing set ids, then questions whose numbered sections
    are all absent from their label). Reads only; nothing is spent."""
    documents = gold_documents(db, gold)
    problems = [f"Missing label {set_id}" for set_id in gold.set_ids if set_id not in documents]
    if documents:
        present: dict[uuid.UUID, set[str]] = {}
        for document_id, section in db.execute(
            select(Chunk.document_id, Chunk.section)
            .where(Chunk.document_id.in_(list(documents.values())), Chunk.section.is_not(None))
            .distinct()
            .limit(20_000)
        ).all():
            if section is not None:
                present.setdefault(document_id, set()).add(section)
        for q in gold.questions:
            if q.set_id not in documents:
                continue
            sections = present.get(documents[q.set_id], set())
            numbered = [s for s in q.sections if is_numbered(s)]
            if not any(section_matches(s, have, None) for s in numbered for have in sections):
                problems.append(f"Question {q.id} has none of its sections")
    return documents, problems


def cited_expected(question: GoldQuestion, document_id: uuid.UUID, cited: Sequence[Passage]) -> bool:
    """At least one cited passage is in the question's own label and in one of its expected sections."""
    return any(
        p.document_id == document_id
        and any(section_matches(s, p.section, p.heading) for s in question.sections)
        for p in cited
    )


def _utcnow() -> datetime:
    return datetime.now(UTC)


def mark_stale(db: Session, now: datetime | None = None) -> int:
    """Answer runs still 'running' with no progress written for QUIET_AFTER (heartbeat_at, else the start),
    or started more than STALE_AFTER ago, died with their process: mark them stopped. Called at startup and
    on every read and start, so a row is never left running forever."""
    now = now or _utcnow()
    result = db.execute(
        update(EvalRun)
        .where(
            EvalRun.kind == KIND,
            EvalRun.status == "running",
            or_(
                EvalRun.created_at < now - STALE_AFTER,
                func.coalesce(EvalRun.heartbeat_at, EvalRun.created_at) < now - QUIET_AFTER,
            ),
        )
        .values(status="error", error=STOPPED, finished_at=now)
    )
    count = int(getattr(result, "rowcount", 0) or 0)
    if count:
        log.warning("quality.marked_stale", runs=count)
    return count


class SpendLimit(Exception):
    pass


@dataclass
class Spent:
    """The run's spend so far, kept outside the question loop so a run that stops still records it."""

    usd: float = 0.0


@dataclass
class Runner:
    sessions: Callable[[], AbstractContextManager[Session]]
    embedder: Embedder | None
    answerer: Answerer | None
    judge: Judge | None
    settings: Settings
    gold: GoldSet
    clock: Callable[[], float] = field(default=time.monotonic)

    def run(self, run_id: uuid.UUID) -> None:
        started = self.clock()
        scored: list[Scored] = []
        spent = Spent()
        problems: list[str] = []
        error: str | None = None
        prechecked = False
        try:
            with self.sessions() as db:
                documents, problems = precheck(db, self.gold)
                db.commit()
            if problems:
                error = GOLD_MISMATCH
            else:
                prechecked = True
                if not self._progress(run_id, 0):
                    raise RuntimeError("the run is no longer running")
                self._questions(run_id, documents, scored, spent)
        except SpendLimit:
            error = SPEND_LIMIT
        except JudgeUnavailable:
            error = JUDGE_REFUSED
        except Exception:
            log.exception("quality.run_crashed", run_id=str(run_id))
            error = CRASHED
        metrics = summarize(
            scored,
            self.gold,
            cost_usd=spent.usd,  # every paid call, including those of a run that stopped
            duration_s=self.clock() - started,
            answer_model=self.answerer.answer_model if self.answerer else None,
            judge_model=self.judge.model if self.judge else None,
            goal=None if error else targets(self.settings),
            problems=problems,
            prechecked=prechecked,
        )
        self._finish(run_id, metrics, error)

    def _questions(
        self, run_id: uuid.UUID, documents: dict[str, uuid.UUID], scored: list[Scored], spent: Spent
    ) -> None:
        if self.embedder is None or self.answerer is None or self.judge is None:
            raise RuntimeError("not configured")
        gold_ids = list(dict.fromkeys(documents.values()))
        items: list[tuple[str, str, GoldQuestion | None]] = [
            (q.id, q.question, q) for q in self.gold.questions
        ]
        items += [(q.id, q.question, None) for q in self.gold.out_of_scope]
        cap = self.settings.eval_max_cost_usd
        last = 0.0  # what the previous question cost
        for n, (qid, text, gq) in enumerate(items, start=1):
            # Not started when it would likely cross the cap, so the run stops before paying for it.
            if spent.usd + last > cap:
                raise SpendLimit
            before = spent.usd
            # A provider failure while embedding or searching ends the run (every later question would fail
            # the same way); a failed answer is scored as not answered and the run goes on.
            scored.append(self._one(qid, text, gq, documents, gold_ids, spent))
            last = spent.usd - before
            # The hard stop. After the last question nothing is left to save, so a complete run is kept.
            if spent.usd > cap and n < len(items):
                raise SpendLimit
            if not self._progress(run_id, n):
                raise RuntimeError("the run is no longer running")

    def _one(
        self,
        qid: str,
        text: str,
        gq: GoldQuestion | None,
        documents: dict[str, uuid.UUID],
        gold_ids: list[uuid.UUID],
        spent: Spent,
    ) -> Scored:
        assert self.embedder is not None and self.answerer is not None and self.judge is not None
        in_scope = gq is not None
        with self.sessions() as db:
            vector = live.query_embedder(db, self.embedder).embed_query(text)
            found = retrieve(
                db,
                None,
                text,
                vector,
                min_similarity=self.settings.retrieval_min_similarity,
                min_keyword_similarity=self.settings.retrieval_keyword_min_similarity,
                document_ids=gold_ids,
            )
            db.commit()  # nothing held while the answer model writes
        stream = self.answerer.answer(text, found, len(gold_ids))
        if isinstance(stream, RefusalStream):
            spent.usd += stream.result.cost_usd
            return Scored(qid, in_scope, "refused")
        try:
            for _ in stream:  # read to the end, as chat does
                pass
        except AnswerFailed as exc:
            log.warning("quality.answer_failed", question=qid, reason=str(exc))
            usage = stream.usage_so_far()
            spent.usd += usage.cost_usd(self.answerer.answer_model) if usage else 0.0
            return Scored(qid, in_scope, "error")
        result = stream.result
        assert result is not None
        spent.usd += result.cost_usd
        cut_off = result.stop_reason == "max_tokens" and not result.grounded
        if result.unsafe or result.stop_reason == "refusal" or not result.text or cut_off:
            return Scored(qid, in_scope, "error")
        if not result.grounded:
            return Scored(qid, in_scope, "refused")
        one = Scored(qid, in_scope, "answered")
        if gq is None:
            return one  # an out of scope question answered: a wrong refusal, never judged
        cited = [
            found.passages[c.number - 1] for c in result.citations if 1 <= c.number <= len(found.passages)
        ]
        one.cited_expected = cited_expected(gq, documents[gq.set_id], cited)
        # The judge grades the answer as chat stores and shows it (after grounding), not the raw stream.
        grade = self.judge.grade(text, [p.text for p in found.passages], result.text)
        spent.usd += self.judge.cost_usd(grade)
        one.faithful, one.relevant, one.judge_error = grade.faithful, grade.relevant, not grade.ok
        return one

    def _progress(self, run_id: uuid.UUID, done: int) -> bool:
        """Writes progress, the pre check marker and the gold set, and moves the heartbeat; False when the
        row is no longer running."""
        gold = {"name": self.gold.name, "version": self.gold.version, "count": self.gold.count}
        with self.sessions() as db:
            result = db.execute(
                update(EvalRun)
                .where(EvalRun.id == run_id, EvalRun.status == "running")
                .values(metrics={"progress": done, "prechecked": True, "gold": gold}, heartbeat_at=_utcnow())
            )
            db.commit()
            return bool(getattr(result, "rowcount", 0))

    def _finish(self, run_id: uuid.UUID, metrics: Metrics, error: str | None) -> None:
        values: dict[str, Any] = {
            "status": "error" if error else "done",
            "error": error,
            "metrics": metrics.model_dump(),
            "finished_at": _utcnow(),
        }
        with self.sessions() as db:
            db.rollback()
            db.execute(
                update(EvalRun).where(EvalRun.id == run_id, EvalRun.status == "running").values(**values)
            )
            db.commit()
        log.info("quality.run_finished", run_id=str(run_id), status=values["status"], cost=metrics.cost_usd)


def started_since(db: Session, since: datetime) -> int:
    """Runs started since then that use up the hourly start: running, done, or stopped after passing the
    pre check (metrics.prechecked, even one that crashed before spending anything), or after spending money
    (cost_usd above 0, or progress above 0). A run that ended in the free pre check does not count."""
    spent = or_(
        EvalRun.metrics["prechecked"].as_boolean().is_(True),
        func.coalesce(EvalRun.metrics["cost_usd"].as_float(), 0) > 0,
        func.coalesce(EvalRun.metrics["progress"].as_integer(), 0) > 0,
    )
    return int(
        db.execute(
            select(func.count(EvalRun.id)).where(
                EvalRun.kind == KIND,
                EvalRun.created_at >= since,
                or_(EvalRun.status.in_(("running", "done")), spent),
            )
        ).scalar_one()
    )
