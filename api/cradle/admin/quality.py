"""Netops Answer quality (4.5): answers with sources by day, and answer evaluations on the gold set.

GET /api/admin/quality reads; POST /api/admin/quality/runs starts one evaluation. Starting is guarded in
Postgres so it holds across replicas: model keys, the judge model and both judge prices must be set (503;
prices above 0, so the spend guard sees judge cost), no run may be going (409, checked under a transaction
advisory lock) and at most one run may start per hour, by any admin (429; a run that ended in the free pre
check does not count, one that passed it does even if it then crashed). The run itself is one background
worker (quality/run.py).
"""

import math
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from fastapi import BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import and_, func, select, text
from sqlalchemy.orm import Session

from cradle import audit
from cradle.admin import router
from cradle.admin.common import (
    PersonRef,
    chicago_day,
    chicago_midnight,
    chicago_today,
    outcome_of,
    person_ref,
    reads_allowed,
)
from cradle.answer.claude import Answerer, get_answerer
from cradle.auth.deps import admin_write_allowed, require_admin
from cradle.core.config import Settings, get_settings
from cradle.core.db import get_db, session_factory
from cradle.core.logging import in_request_context, log
from cradle.embeddings.client import Embedder, get_embedder
from cradle.models import EvalRun, Message, User
from cradle.quality import gold as gold_set
from cradle.quality.judge import Judge, get_judge
from cradle.quality.run import KIND, Runner, Targets, mark_stale, started_since, targets

PERIODS = (7, 14, 30)
LOCK_KEY = 7_302_514_010  # transaction advisory lock taken while a run is claimed
HOURLY = timedelta(hours=1)
RECENT_RUNS = 10
SPARK_RUNS = 7
ESTIMATE_MINUTES = 5  # before any run has finished
ESTIMATE_COST_USD = 1.0
JUDGE_UNSET = "Set EVAL_JUDGE_MODEL and its prices on Railway to run evaluations."
KEYS_MISSING = "Model keys are not set up, so evaluations cannot run."
RUNNING = "An evaluation is already running. Wait for it to finish."
TOO_SOON = "An evaluation was started in the last hour. Try again later."
NOT_CONFIGURED_CODE = "quality_not_configured"
PRICES_UNSET_CODE = "quality_judge_prices_unset"
RUNNING_CODE = "quality_running"
TOO_SOON_CODE = "quality_too_soon"


class GoldRef(BaseModel):
    name: str
    version: int
    count: int


class RunSummary(BaseModel):
    id: uuid.UUID
    status: Literal["running", "done", "error"]
    started_at: datetime
    finished_at: datetime | None
    started_by: PersonRef | None
    gold: GoldRef
    questions_done: int
    questions: int
    faithful: float | None
    relevant: float | None
    citations_correct: float | None
    refusals_correct: float | None
    answered_in_scope: float | None
    result: Literal["passed", "below_target"] | None
    error: str | None
    cost_usd: float | None
    duration_s: float | None
    answer_model: str | None
    judge_model: str | None


class AnswersWithSources(BaseModel):
    value: float | None  # 0 to 1
    previous: float | None
    series: list[float | None]
    prev_series: list[float | None]
    labels: list[str]  # ISO dates of the current period, oldest first


class CanRun(BaseModel):
    ok: bool
    reason: str | None
    code: str | None


class Estimate(BaseModel):
    minutes: int
    cost_usd: float


class GoldSummary(BaseModel):
    name: str
    count: int


class Spark(BaseModel):
    faithful: list[float]
    refusals_correct: list[float]


class Quality(BaseModel):
    period_days: int
    answers_with_sources: AnswersWithSources
    latest: RunSummary | None
    runs: list[RunSummary]
    running: RunSummary | None
    can_run: CanRun
    estimate: Estimate
    gold: GoldSummary
    spark: Spark
    targets: Targets


class StartedRun(BaseModel):
    run: RunSummary


class Refusal(Exception):
    def __init__(self, status: int, message: str, code: str):
        super().__init__(message)
        self.status, self.message, self.code = status, message, code


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def summary(db: Session, run: EvalRun) -> RunSummary:
    m = run.metrics if isinstance(run.metrics, dict) else {}
    gold = gold_set.load()
    stored_gold = m.get("gold") if isinstance(m.get("gold"), dict) else None
    ref = (
        GoldRef(
            name=str(stored_gold["name"]),
            version=int(stored_gold["version"]),
            count=int(stored_gold["count"]),
        )
        if stored_gold and {"name", "version", "count"} <= stored_gold.keys()
        else GoldRef(name=gold.name, version=gold.version, count=gold.count)
    )
    status: Literal["running", "done", "error"] = (
        "running" if run.status == "running" else "done" if run.status == "done" else "error"
    )
    result = m.get("result") if status == "done" and m.get("result") in ("passed", "below_target") else None
    progress = m.get("progress")
    return RunSummary(
        id=run.id,
        status=status,
        started_at=run.created_at,
        finished_at=run.finished_at,
        started_by=person_ref(db.get(User, run.started_by)) if run.started_by else None,
        gold=ref,
        questions_done=int(progress) if isinstance(progress, int) else (ref.count if status == "done" else 0),
        questions=ref.count,
        faithful=_number(m.get("faithful")),
        relevant=_number(m.get("relevant")),
        citations_correct=_number(m.get("citations_correct")),
        refusals_correct=_number(m.get("refusals_correct")),
        answered_in_scope=_number(m.get("answered_in_scope")),
        result=result,
        error=run.error,
        cost_usd=_number(m.get("cost_usd")),
        duration_s=_number(m.get("duration_s")),
        answer_model=m.get("answer_model") if isinstance(m.get("answer_model"), str) else None,
        judge_model=m.get("judge_model") if isinstance(m.get("judge_model"), str) else None,
    )


def _ratio(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def answers_with_sources(db: Session, days: int) -> AnswersWithSources:
    """Answered or not in documents questions in the period (safety and declined turns excluded) with at
    least one citation, over all of them, per Chicago day; the previous period is the days before."""
    today = chicago_today()
    start_day = today - timedelta(days=days)
    previous_day = today - timedelta(days=2 * days)
    has_citation = and_(
        func.jsonb_typeof(Message.citations) == "array", func.jsonb_array_length(Message.citations) > 0
    )
    rows = (
        select(chicago_day().label("day"), has_citation.label("cited"))
        .where(
            Message.role == "assistant",
            outcome_of().in_(("answered", "not_in_documents")),
            Message.created_at >= chicago_midnight(previous_day),
            Message.created_at < chicago_midnight(today),
        )
        .subquery()
    )
    per_day: dict[date, tuple[int, int]] = {
        d: (int(total), int(cited))
        for d, total, cited in db.execute(
            select(rows.c.day, func.count(), func.count().filter(rows.c.cited))
            .group_by(rows.c.day)
            .limit(2 * days + 2)
        ).all()
    }
    current = [start_day + timedelta(days=i) for i in range(days)]
    before = [previous_day + timedelta(days=i) for i in range(days)]

    def totals(span: list[date]) -> tuple[int, int]:
        return sum(per_day.get(d, (0, 0))[0] for d in span), sum(per_day.get(d, (0, 0))[1] for d in span)

    def series(span: list[date]) -> list[float | None]:
        return [_ratio(per_day[d][1], per_day[d][0]) if d in per_day else None for d in span]

    now_total, now_cited = totals(current)
    prev_total, prev_cited = totals(before)
    return AnswersWithSources(
        value=_ratio(now_cited, now_total),
        previous=_ratio(prev_cited, prev_total),
        series=series(current),
        prev_series=series(before),
        labels=[d.isoformat() for d in current],
    )


def _running(db: Session) -> EvalRun | None:
    return db.execute(
        select(EvalRun)
        .where(EvalRun.kind == KIND, EvalRun.status == "running")
        .order_by(EvalRun.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def configured(
    settings: Settings, embedder: Embedder | None, answerer: Answerer | None, judge: Judge | None
) -> None:
    if not settings.eval_judge_model:
        raise Refusal(503, JUDGE_UNSET, NOT_CONFIGURED_CODE)
    if settings.eval_judge_usd_per_million_input <= 0 or settings.eval_judge_usd_per_million_output <= 0:
        # Prices of 0 would make every judge call look free to the spend guard.
        raise Refusal(503, JUDGE_UNSET, PRICES_UNSET_CODE)
    if embedder is None or answerer is None or judge is None:
        raise Refusal(503, KEYS_MISSING, NOT_CONFIGURED_CODE)


def check_start(
    db: Session,
    settings: Settings,
    embedder: Embedder | None,
    answerer: Answerer | None,
    judge: Judge | None,
    now: datetime,
) -> None:
    """The three guards, in order: configured (503), nothing running (409), none started this hour (429)."""
    configured(settings, embedder, answerer, judge)
    if _running(db) is not None:
        raise Refusal(409, RUNNING, RUNNING_CODE)
    if started_since(db, now - HOURLY):
        raise Refusal(429, TOO_SOON, TOO_SOON_CODE)


def _estimate(last: EvalRun | None) -> Estimate:
    if last is None or not isinstance(last.metrics, dict):
        return Estimate(minutes=ESTIMATE_MINUTES, cost_usd=ESTIMATE_COST_USD)
    seconds = _number(last.metrics.get("duration_s"))
    cost = _number(last.metrics.get("cost_usd"))
    return Estimate(
        minutes=max(1, math.ceil(seconds / 60)) if seconds is not None else ESTIMATE_MINUTES,
        cost_usd=round(cost, 2) if cost is not None else ESTIMATE_COST_USD,
    )


@router.get("/quality")
def quality(
    request: Request,
    days: int = Query(14),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    embedder: Embedder | None = Depends(get_embedder),
    answerer: Answerer | None = Depends(get_answerer),
    judge: Judge | None = Depends(get_judge),
) -> Quality:
    reads_allowed(request, admin)
    if days not in PERIODS:
        raise HTTPException(422, "Some fields are missing or not valid.")
    now = datetime.now(UTC)
    if mark_stale(db, now):
        db.commit()
    runs = list(
        db.execute(
            select(EvalRun)
            .where(EvalRun.kind == KIND)
            .order_by(EvalRun.created_at.desc(), EvalRun.id)
            .limit(RECENT_RUNS)
        ).scalars()
    )
    done = list(
        db.execute(
            select(EvalRun)
            .where(EvalRun.kind == KIND, EvalRun.status == "done")
            .order_by(EvalRun.created_at.desc(), EvalRun.id)
            .limit(SPARK_RUNS)
        ).scalars()
    )
    done.reverse()  # oldest first
    running = _running(db)
    try:
        check_start(db, settings, embedder, answerer, judge, now)
        can_run = CanRun(ok=True, reason=None, code=None)
    except Refusal as refusal:
        can_run = CanRun(ok=False, reason=refusal.message, code=refusal.code)
    latest = done[-1] if done else None
    gold = gold_set.load()

    def spark(key: str) -> list[float]:
        return [v for r in done if (v := _number((r.metrics or {}).get(key))) is not None]

    return Quality(
        period_days=days,
        answers_with_sources=answers_with_sources(db, days),
        latest=summary(db, latest) if latest else None,
        runs=[summary(db, r) for r in runs],
        running=summary(db, running) if running else None,
        can_run=can_run,
        estimate=_estimate(latest),
        gold=GoldSummary(name=gold.name, count=gold.count),
        spark=Spark(faithful=spark("faithful"), refusals_correct=spark("refusals_correct")),
        targets=targets(settings),
    )


def get_runner(
    embedder: Embedder | None = Depends(get_embedder),
    answerer: Answerer | None = Depends(get_answerer),
    judge: Judge | None = Depends(get_judge),
    settings: Settings = Depends(get_settings),
) -> Runner:
    """FastAPI dependency; tests replace it with one bound to the test session and fakes."""
    return Runner(
        sessions=session_factory(),
        embedder=embedder,
        answerer=answerer,
        judge=judge,
        settings=settings,
        gold=gold_set.load(),
    )


def _refused(request: Request, refusal: Refusal) -> JSONResponse:
    """A plain message and a code; returned directly because the app's handler hides every 5xx message."""
    return JSONResponse(
        {"error": refusal.message, "code": refusal.code, "request_id": request.state.request_id},
        status_code=refusal.status,
    )


@router.post("/quality/runs", status_code=202, response_model=StartedRun)
def start_run(
    request: Request,
    background: BackgroundTasks,
    admin: User = Depends(admin_write_allowed),
    db: Session = Depends(get_db),
    runner: Runner = Depends(get_runner),
) -> StartedRun | JSONResponse:
    now = datetime.now(UTC)
    settings = runner.settings
    if mark_stale(db, now):
        db.commit()
    try:
        # Checked once before the lock so a refusal answers at once, then again holding it: two admins (or
        # two replicas) starting together cannot both pass.
        check_start(db, settings, runner.embedder, runner.answerer, runner.judge, now)
        if not db.execute(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": LOCK_KEY}).scalar():
            raise Refusal(409, RUNNING, RUNNING_CODE)
        check_start(db, settings, runner.embedder, runner.answerer, runner.judge, now)
    except Refusal as refusal:  # nothing was written; the lock, if taken, ends with the request's session
        log.info("quality.start_refused", code=refusal.code)
        return _refused(request, refusal)
    gold = runner.gold
    run = EvalRun(
        id=uuid.uuid4(),
        kind=KIND,
        status="running",
        started_by=admin.id,
        heartbeat_at=now,
        metrics={"progress": 0, "gold": {"name": gold.name, "version": gold.version, "count": gold.count}},
    )
    db.add(run)
    db.flush()
    audit.record(
        db,
        "quality.run",
        actor_id=admin.id,
        target_type="eval_run",
        target_id=str(run.id),
        details={"gold": gold.name, "questions": gold.count},
    )
    db.commit()
    db.refresh(run)
    background.add_task(in_request_context(runner.run), run.id)  # runs after the response is sent
    return StartedRun(run=summary(db, run))
