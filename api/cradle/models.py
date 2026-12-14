"""Database tables (Architecture.md section 4)."""

import uuid
from datetime import date, datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column

from cradle.core.db import Base

EMBED_DIMENSIONS = 1024


def _id() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class User(Base):
    """One Google account is exactly one kind: a user (app host) or an admin (admin host)."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("kind IN ('user', 'admin')", name="users_kind"),
        CheckConstraint(
            "external_check IS NULL OR external_check IN ('on', 'off')", name="users_external_check"
        ),
    )

    id: Mapped[uuid.UUID] = _id()
    google_sub: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    daily_question_limit: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _created()
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Goes into every session token. Sign out adds 1, which ends every session issued before it.
    session_epoch: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # Copy of the Google profile photo, saved at sign in (auth/avatars.py); null shows initials.
    avatar_key: Mapped[str | None] = mapped_column(String(100))
    avatar_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # External check for this person, set in netops: "on", "off", or null to follow the app setting.
    external_check: Mapped[str | None] = mapped_column(String(8))


class AdminGrant(Base):
    """A portal admin added in netops by an owner (owners are ADMIN_EMAILS). Removing one sets removed_at;
    rows are kept for the audit trail, so the email is unique only among active grants."""

    __tablename__ = "admin_grants"
    __table_args__ = (
        CheckConstraint("email = lower(email)", name="admin_grants_email_lower"),
        Index(
            "admin_grants_active_email",
            "email",
            unique=True,
            postgresql_where=text("removed_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    added_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = _created()
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    removed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))


class Invite(Base):
    __tablename__ = "invites"

    email: Mapped[str] = mapped_column(String(320), primary_key=True)
    invited_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at: Mapped[datetime] = _created()


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint("visibility IN ('private', 'shared')", name="documents_visibility"),
        CheckConstraint(
            "status IN ('queued', 'uploaded', 'processing', 'ready', 'failed')", name="documents_status"
        ),
        Index("documents_owner", "owner_id", "created_at"),
        Index(
            "documents_shared_source",
            "source_kind",
            "source_ref",
            unique=True,
            postgresql_where=text("visibility = 'shared' AND source_ref IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _id()
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    visibility: Mapped[str] = mapped_column(String(10), nullable=False, default="private")
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    filename: Mapped[str] = mapped_column(String(300), nullable=False)
    r2_key: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    page_count: Mapped[int | None] = mapped_column(Integer)
    # queued (waiting for a bulk DailyMed import, no file yet), uploaded, processing, ready or failed.
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="uploaded")
    error: Mapped[str | None] = mapped_column(Text)
    embed_model: Mapped[str | None] = mapped_column(String(100))
    # Ingest progress, shown while the document is read: pages covered by finished embedding batches (0 once
    # parsing is done), and when the current run started. Both reset at the start of every run.
    pages_done: Mapped[int | None] = mapped_column(Integer)
    processing_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Distinct headed sections the chunker found, stored when ingest finishes; null until ready.
    section_count: Mapped[int | None] = mapped_column(Integer)
    # Where a shared label came from: "dailymed" with the set id and SPL version, or null for an upload.
    source_kind: Mapped[str | None] = mapped_column(String(20))
    source_ref: Mapped[str | None] = mapped_column(String(64))
    source_version: Mapped[str | None] = mapped_column(String(20))
    created_at: Mapped[datetime] = _created()


class LibraryEntry(Base):
    """A shared label a user account has put in its library. Shared documents are visible only through
    an entry (documents/access.py); deleting either side removes the entry."""

    __tablename__ = "library_entries"
    __table_args__ = (Index("library_entries_document", "document_id"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    created_at: Mapped[datetime] = _created()


class Chunk(Base):
    __tablename__ = "chunks"
    __table_args__ = (
        Index(
            "chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("chunks_tsv_gin", "tsv", postgresql_using="gin"),
        Index("chunks_document", "document_id", "ordinal"),
    )

    id: Mapped[uuid.UUID] = _id()
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    section: Mapped[str | None] = mapped_column(String(20))
    heading: Mapped[str | None] = mapped_column(String(300))
    page_start: Mapped[int] = mapped_column(Integer, nullable=False)
    page_end: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding: Mapped[Any] = mapped_column(Vector(EMBED_DIMENSIONS))
    # Filled by a search index rebuild with the new model, then moved into embedding in one transaction.
    embedding_next: Mapped[Any] = mapped_column(Vector(EMBED_DIMENSIONS), nullable=True, deferred=True)
    # Set at ingest when the text looks like instructions to a model (ingest/injection.py). The text is never
    # changed: the passage stays searchable and the answer prompt marks it as quoted content.
    instruction_like: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    tsv: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('english', coalesce(heading, '') || ' ' || text)", persisted=True),
    )


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (Index("conversations_user", "user_id", "created_at"),)

    id: Mapped[uuid.UUID] = _id()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = _created()


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'assistant')", name="messages_role"),
        CheckConstraint(
            "outcome IS NULL OR outcome IN ('answered', 'refused', 'flagged', 'error', 'reply', 'clarify')",
            name="messages_outcome",
        ),
        Index("messages_conversation", "conversation_id", "created_at"),
        Index("messages_created", "created_at"),
    )

    id: Mapped[uuid.UUID] = _id()
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(10), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    citations: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    outcome: Mapped[str | None] = mapped_column(String(10))
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    request_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created()


class DeletedQuestions(Base):
    """Questions asked today in conversations the person has since deleted.

    The daily cap counts stored questions, so without this tally deleting history would hand the
    questions back. One row per person per UTC day; the cap adds it to today's count.
    """

    __tablename__ = "deleted_questions"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    count: Mapped[int] = mapped_column(Integer, nullable=False)
    # Free turns (replies and clarify cards) from those conversations, so deleting cannot renew the
    # day's free allowance either.
    free: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")


class AuditLog(Base):
    """Every admin action and refused sign in. Rows are never updated or deleted."""

    __tablename__ = "audit_log"
    __table_args__ = (
        Index("audit_log_created", "created_at"),
        Index("audit_log_target", "target_type", "target_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    action: Mapped[str] = mapped_column(String(60), nullable=False)
    target_type: Mapped[str | None] = mapped_column(String(30))
    target_id: Mapped[str | None] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(String(500))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    # Where the request came from: the city Cloudflare saw, and short browser and OS names parsed from the
    # User-Agent (never the raw string). Null for entries written outside a request.
    city: Mapped[str | None] = mapped_column(String(80))
    browser: Mapped[str | None] = mapped_column(String(30))
    os: Mapped[str | None] = mapped_column(String(30))
    created_at: Mapped[datetime] = _created()


class IndexBuild(Base):
    """One search index rebuild: running, then finished or failed."""

    __tablename__ = "index_builds"
    __table_args__ = (
        CheckConstraint("status IN ('running', 'finished', 'failed')", name="index_builds_status"),
        Index("index_builds_started", "started_at"),
    )

    id: Mapped[uuid.UUID] = _id()
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    reason: Mapped[str | None] = mapped_column(String(300))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    total: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    done: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    error: Mapped[str | None] = mapped_column(String(300))


class IndexState(Base):
    """The one row saying which model the stored embeddings use (queries and ingests embed with it), and
    the build running now, if any."""

    __tablename__ = "index_state"
    __table_args__ = (CheckConstraint("id = 1", name="index_state_single_row"),)

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, default=1)
    live_model: Mapped[str | None] = mapped_column(String(100))
    building_model: Mapped[str | None] = mapped_column(String(100))
    build_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("index_builds.id", ondelete="SET NULL"))


class AppSetting(Base):
    """A setting changed in netops, one row per key. A missing row means the default (off)."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class ExternalCheck(Base):
    """One External check of one stored answer, run only on its owner's request. Web text is kept here and
    nowhere else: never in messages.content or citations, never in a later prompt."""

    __tablename__ = "external_checks"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'done', 'error')", name="external_checks_status"),
        Index("external_checks_user", "user_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _id()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    # Set null when the message is deleted: the row stays and still counts toward the daily cap, and its
    # result is never shown again (the conversation load finds checks only by a live message id).
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("messages.id", ondelete="SET NULL"), unique=True, nullable=True
    )
    # 'pending' from just before the paid call until it is stored as 'done' or 'error'. A pending row counts
    # toward the daily cap and is never shown as a result; one older than ten minutes is shown as an error.
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    metrics: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = _created()


class EvalRun(Base):
    """One evaluation run. Answer runs (4.5) are started in netops: running, then done or error."""

    __tablename__ = "eval_runs"
    __table_args__ = (
        CheckConstraint("kind IN ('retrieval', 'answer')", name="eval_runs_kind"),
        CheckConstraint("status IN ('running', 'done', 'error')", name="eval_runs_status"),
        Index("eval_runs_kind_created", "kind", "created_at"),
    )

    id: Mapped[uuid.UUID] = _id()
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _created()
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="done")
    started_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String(300))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # last progress write
