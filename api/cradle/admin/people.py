"""Netops users: the list, the person page, daily limits and suspensions. User accounts only; an admin
account id answers 404 here as an unknown id does. Every write is audited with actor, target and reason."""

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

from fastapi import Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import and_, func, select, update
from sqlalchemy.orm import Session

from cradle import audit
from cradle.admin import router
from cradle.admin.common import (
    AVATARS,
    OUTCOME_KEYS,
    Outcome,
    PersonRef,
    Status,
    chicago_day,
    chicago_midnight,
    chicago_today,
    cost_usd,
    initials,
    outcome_of,
    people_query,
    person_question,
    person_ref,
    reads_allowed,
    search_filter,
)
from cradle.admin.questions import QuestionRow, question_rows
from cradle.auth.avatars import get_avatar_store, serve_avatar, url_for_viewer
from cradle.auth.deps import admin_write_allowed, require_admin
from cradle.chat.external import Mode, mode_of, used_today
from cradle.core.config import Settings, get_settings
from cradle.core.db import get_db
from cradle.documents.routes import times_cited
from cradle.models import AuditLog, Conversation, Document, Message, User
from cradle.storage import ObjectStore

NOT_FOUND = "User not found."
PERSON_DAYS = 14
PERSON_QUESTIONS = 10
PERSON_DOCUMENTS = 50
PERSON_ACTIONS = 20
PERSON_OUTCOMES: tuple[Outcome, ...] = ("answered", "not_in_documents", "failed")
Filter = Literal["all", "active", "at_limit", "suspended"]


class UserRow(BaseModel):
    id: uuid.UUID
    name: str
    email: str
    initials: str
    avatar_url: str | None
    status: Status
    today_used: int
    today_limit: int
    questions_7d: int
    joined: datetime
    last_seen: datetime | None


class UserCounts(BaseModel):
    all: int
    active: int
    at_limit: int
    suspended: int


class UsersPage(BaseModel):
    counts: UserCounts  # per filter, after the search
    total: int  # rows matching this filter and search
    limit: int
    offset: int
    signup_mode: Literal["open", "invite"]
    rows: list[UserRow]


def _row(r: Any) -> UserRow:
    return UserRow(
        id=r.id,
        name=r.name,
        email=r.email,
        initials=initials(r.name, r.email),
        avatar_url=url_for_viewer(r.id, r.avatar_key, r.avatar_updated_at, AVATARS),
        status=r.status,
        today_used=int(r.used_today),
        today_limit=int(r.day_limit),
        questions_7d=int(r.questions_7d),
        joined=r.created_at,
        last_seen=r.last_seen,
    )


@router.get("/avatars/{user_id}")
def admin_avatar(
    request: Request,
    user_id: uuid.UUID,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    store: ObjectStore | None = Depends(get_avatar_store),
) -> Response:
    """Any account's saved photo, for admins on the admin host (the router checks both)."""
    return serve_avatar(request, db, admin, user_id, store)


@router.get("/users")
def list_users(
    request: Request,
    filter: Filter = "all",
    q: str = Query("", max_length=100),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0, le=100_000),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> UsersPage:
    reads_allowed(request, admin)
    base = people_query(settings)
    if q.strip():
        base = base.where(search_filter(q.strip()))
    people = base.subquery()
    by_status: dict[str, int] = dict(
        db.execute(select(people.c.status, func.count()).group_by(people.c.status).limit(3)).all()
    )
    counts = UserCounts(
        all=sum(by_status.values()),
        active=by_status.get("active", 0),
        at_limit=by_status.get("at_limit", 0),
        suspended=by_status.get("suspended", 0),
    )
    rows_query = select(people)
    if filter != "all":
        rows_query = rows_query.where(people.c.status == filter)
    rows = db.execute(
        rows_query.order_by(people.c.last_seen.desc().nulls_last(), people.c.created_at.desc(), people.c.id)
        .limit(limit)
        .offset(offset)
    ).all()
    return UsersPage(
        counts=counts,
        total=counts.all if filter == "all" else getattr(counts, filter),
        limit=limit,
        offset=offset,
        signup_mode=settings.signup_mode,
        rows=[_row(r) for r in rows],
    )


def _person_row(db: Session, user_id: uuid.UUID, settings: Settings) -> Any:
    people = people_query(settings).subquery()
    row = db.execute(select(people).where(people.c.id == user_id)).first()
    if row is None:
        raise HTTPException(404, NOT_FOUND)
    return row


# Person page


class LimitInfo(BaseModel):
    value: int  # the limit in force
    custom: bool  # a personal limit set in netops (otherwise the DAILY_QUESTION_CAP default)
    default: int
    set_by: PersonRef | None  # from the audit log; null when never changed in netops
    set_at: datetime | None


class Compared(BaseModel):
    value: float | None
    compare: float | None
    spark: list[float | None] = []  # one value per day, oldest first (null share on a day with no questions)


class Week(BaseModel):
    """The last 7 days (rolling, from now), for the Users page person sheet. Flagged turns excluded."""

    questions: int
    cited_share: float | None
    documents: int  # private documents uploaded
    spend_usd: float


class Spend(BaseModel):
    total_usd: float
    per_question_usd: float | None


class Documents(BaseModel):
    added: int
    reading: int  # uploaded or still being read


class DayCount(BaseModel):
    date: date
    questions: int


class PersonDocument(BaseModel):
    id: uuid.UUID
    title: str
    status: str
    pages: int | None
    times_cited: int


class AdminAction(BaseModel):
    id: int
    action: str
    actor: PersonRef | None
    reason: str | None
    details: dict[str, Any]
    created_at: datetime


class PersonExternalCheck(BaseModel):
    mode: Mode  # "default" follows the setting for everyone
    used_today: int  # checks since midnight UTC
    limit: int


class PersonPage(BaseModel):
    user: UserRow
    limit: LimitInfo
    external_check: PersonExternalCheck
    # Last 14 Chicago days including today. compare: the 14 days before that.
    questions_14d: Compared
    # Share of their questions answered with sources; compare: the same share across all users.
    cited_share: Compared
    week: Week
    documents: Documents
    spend_14d: Spend
    per_day: list[DayCount]
    outcomes: dict[Outcome, int]  # answered, not_in_documents, failed (never safety or declined)
    recent_questions: list[QuestionRow]
    document_list: list[PersonDocument]
    admin_actions: list[AdminAction]


def _actors(db: Session, ids: set[uuid.UUID]) -> dict[uuid.UUID, User]:
    if not ids:
        return {}
    return {u.id: u for u in db.execute(select(User).where(User.id.in_(ids)).limit(len(ids))).scalars()}


@router.get("/users/{user_id}")
def person(
    request: Request,
    user_id: uuid.UUID,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PersonPage:
    reads_allowed(request, admin)
    row = _person_row(db, user_id, settings)
    today = chicago_today()
    start = chicago_midnight(today - timedelta(days=PERSON_DAYS - 1))
    previous_start = chicago_midnight(today - timedelta(days=2 * PERSON_DAYS - 1))
    # Flagged turns (safety and declined) never appear on a named person's page, in rows, counts or spend,
    # so the hidden rows in recent questions cannot be matched back to a person (person_question()).
    theirs = Conversation.user_id == user_id
    not_flagged = Message.outcome.is_distinct_from("flagged")

    days_now = (
        select(chicago_day().label("day"), (Message.outcome == "answered").label("answered"))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(theirs, person_question(), Message.created_at >= start)
        .subquery()
    )
    daily: dict[date, tuple[int, int]] = {
        d: (int(n), int(answered_n))
        for d, n, answered_n in db.execute(
            select(days_now.c.day, func.count(), func.count().filter(days_now.c.answered))
            .group_by(days_now.c.day)
            .limit(PERSON_DAYS + 1)
        ).all()
    }
    dates = [today - timedelta(days=PERSON_DAYS - 1 - i) for i in range(PERSON_DAYS)]
    per_day = [DayCount(date=d, questions=daily.get(d, (0, 0))[0]) for d in dates]
    spark_cited: list[float | None] = [
        round(daily[d][1] / daily[d][0], 4) if daily.get(d, (0, 0))[0] else None for d in dates
    ]

    week_start = datetime.now(UTC) - timedelta(days=7)
    week_questions, week_answered = db.execute(
        select(func.count(Message.id), func.count(Message.id).filter(Message.outcome == "answered"))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(theirs, person_question(), Message.created_at >= week_start)
    ).one()
    week_spend = db.execute(
        select(func.coalesce(func.sum(cost_usd()), 0))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(theirs, Message.role == "assistant", not_flagged, Message.created_at >= week_start)
    ).scalar_one()
    week_documents = db.execute(
        select(func.count(Document.id)).where(
            Document.owner_id == user_id, Document.visibility == "private", Document.created_at >= week_start
        )
    ).scalar_one()
    # Grouped in an outer query: the CASE carries bound values, which GROUP BY cannot match by text.
    theirs_now = (
        select(outcome_of().label("outcome"))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(theirs, person_question(), Message.created_at >= start)
        .subquery()
    )
    outcome_counts: dict[str, int] = dict(
        db.execute(
            select(theirs_now.c.outcome, func.count()).group_by(theirs_now.c.outcome).limit(len(OUTCOME_KEYS))
        ).all()
    )
    outcomes: dict[Outcome, int] = {key: int(outcome_counts.get(key, 0)) for key in PERSON_OUTCOMES}
    asked = sum(outcomes.values())
    previous = db.execute(
        select(func.count(Message.id))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(theirs, person_question(), Message.created_at >= previous_start, Message.created_at < start)
    ).scalar_one()
    app_answered, app_asked = db.execute(
        select(func.count(Message.id).filter(Message.outcome == "answered"), func.count(Message.id)).where(
            person_question(),
            Message.created_at >= start,  # the same basis as the person's share
        )
    ).one()
    spend = db.execute(
        select(func.coalesce(func.sum(cost_usd()), 0))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(theirs, Message.role == "assistant", not_flagged, Message.created_at >= start)
    ).scalar_one()
    added, reading = db.execute(
        select(
            func.count(Document.id),
            func.count(Document.id).filter(Document.status.in_(("uploaded", "processing"))),
        ).where(Document.owner_id == user_id, Document.visibility == "private")
    ).one()

    docs = list(
        db.execute(
            select(Document)
            .where(Document.owner_id == user_id, Document.visibility == "private")
            .order_by(Document.created_at.desc())
            .limit(PERSON_DOCUMENTS)
        ).scalars()
    )
    target = db.get(User, user_id)
    assert target is not None
    cited = times_cited(db, target, [d.id for d in docs])

    actions = list(
        db.execute(
            select(AuditLog)
            .where(AuditLog.target_type == "user", AuditLog.target_id == str(user_id))
            .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .limit(PERSON_ACTIONS)
        ).scalars()
    )
    last_limit = next((a for a in actions if a.action == "user.limit"), None)
    if last_limit is None:  # older than the 20 shown
        last_limit = db.execute(
            select(AuditLog)
            .where(
                AuditLog.target_type == "user",
                AuditLog.target_id == str(user_id),
                AuditLog.action == "user.limit",
            )
            .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .limit(1)
        ).scalar_one_or_none()
    actors = _actors(
        db, {a.actor_id for a in [*actions, *([last_limit] if last_limit else [])] if a.actor_id is not None}
    )

    return PersonPage(
        user=_row(row),
        limit=LimitInfo(
            value=int(row.day_limit),
            custom=row.daily_question_limit is not None,
            default=settings.daily_question_cap,
            set_by=person_ref(actors.get(last_limit.actor_id))
            if last_limit and last_limit.actor_id
            else None,
            set_at=last_limit.created_at if last_limit else None,
        ),
        external_check=PersonExternalCheck(
            mode=mode_of(target),
            used_today=used_today(db, user_id),
            limit=settings.external_check_daily_limit,
        ),
        questions_14d=Compared(
            value=asked, compare=int(previous), spark=[float(p.questions) for p in per_day]
        ),
        cited_share=Compared(
            value=round(outcomes["answered"] / asked, 4) if asked else None,
            compare=round(app_answered / app_asked, 4) if app_asked else None,
            spark=spark_cited,
        ),
        week=Week(
            questions=int(week_questions),
            cited_share=round(week_answered / week_questions, 4) if week_questions else None,
            documents=int(week_documents),
            spend_usd=round(float(week_spend), 6),
        ),
        documents=Documents(added=int(added), reading=int(reading)),
        spend_14d=Spend(
            total_usd=round(float(spend), 6),
            per_question_usd=round(float(spend) / asked, 6) if asked else None,
        ),
        per_day=per_day,
        outcomes=outcomes,
        recent_questions=question_rows(db, and_(theirs, person_question()), PERSON_QUESTIONS, 0),
        document_list=[
            PersonDocument(
                id=d.id, title=d.title, status=d.status, pages=d.page_count, times_cited=cited.get(d.id, 0)
            )
            for d in docs
        ],
        admin_actions=[
            AdminAction(
                id=a.id,
                action=a.action,
                actor=person_ref(actors.get(a.actor_id)) if a.actor_id else None,
                reason=a.reason,
                details=a.details,
                created_at=a.created_at,
            )
            for a in actions
        ],
    )


# Writes


class Reason(BaseModel):
    reason: str = Field(min_length=1, max_length=300)

    @field_validator("reason")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("reason is required")
        return value


class LimitChange(Reason):
    limit: int | None = Field(ge=0, le=10_000)


def _user_account(db: Session, user_id: uuid.UUID) -> User:
    """The target row, locked for the change, so two admins changing one account apply in turn."""
    user = db.execute(
        select(User).where(User.id == user_id, User.kind == "user").with_for_update()
    ).scalar_one_or_none()
    if user is None:
        raise HTTPException(404, NOT_FOUND)
    return user


@router.patch("/users/{user_id}/limit")
def change_limit(
    user_id: uuid.UUID,
    body: LimitChange,
    admin: User = Depends(admin_write_allowed),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> UserRow:
    user = _user_account(db, user_id)
    before = user.daily_question_limit
    user.daily_question_limit = body.limit
    audit.record(
        db,
        "user.limit",
        actor_id=admin.id,
        target_type="user",
        target_id=str(user.id),
        reason=body.reason,
        details={
            "from": before,
            "to": body.limit,
            "default": settings.daily_question_cap,
        },
    )
    db.commit()
    return _row(_person_row(db, user_id, settings))


@router.post("/users/{user_id}/suspend")
def suspend(
    user_id: uuid.UUID,
    body: Reason,
    admin: User = Depends(admin_write_allowed),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> UserRow:
    user = _user_account(db, user_id)
    if not user.is_active:
        raise HTTPException(409, "This account is already suspended.")
    # Inactive accounts fail every session check; the epoch bump also ends sessions issued before now,
    # so unsuspending later does not bring an old token back to life.
    db.execute(
        update(User).where(User.id == user.id).values(is_active=False, session_epoch=User.session_epoch + 1)
    )
    audit.record(
        db, "user.suspend", actor_id=admin.id, target_type="user", target_id=str(user.id), reason=body.reason
    )
    db.commit()
    db.refresh(user)
    return _row(_person_row(db, user_id, settings))


@router.post("/users/{user_id}/unsuspend")
def unsuspend(
    user_id: uuid.UUID,
    body: Reason,
    admin: User = Depends(admin_write_allowed),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> UserRow:
    user = _user_account(db, user_id)
    if user.is_active:
        raise HTTPException(409, "This account is not suspended.")
    user.is_active = True
    audit.record(
        db,
        "user.unsuspend",
        actor_id=admin.id,
        target_type="user",
        target_id=str(user.id),
        reason=body.reason,
    )
    db.commit()
    return _row(_person_row(db, user_id, settings))


class ExternalCheckMode(BaseModel):
    mode: Mode


@router.patch("/users/{user_id}/external-check")
def change_external_check(
    user_id: uuid.UUID,
    body: ExternalCheckMode,
    admin: User = Depends(admin_write_allowed),
    db: Session = Depends(get_db),
) -> ExternalCheckMode:
    """This person's External check: on, off, or the same as everyone ("default")."""
    user = _user_account(db, user_id)
    before = mode_of(user)
    user.external_check = None if body.mode == "default" else body.mode
    audit.record(
        db,
        "user.external_check",
        actor_id=admin.id,
        target_type="user",
        target_id=str(user.id),
        details={"from": before, "to": body.mode},
    )
    db.commit()
    return ExternalCheckMode(mode=mode_of(user))
