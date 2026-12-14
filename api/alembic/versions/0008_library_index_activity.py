"""shared label sources, search index rebuilds, and where audit entries came from

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-13

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EMBED_DIMENSIONS = 1024

# Row level for UPDATE and DELETE, statement level for TRUNCATE. Both refuse unless the transaction set
# cradle.audit_retention to on with SET LOCAL, which only the daily retention job does. A row trigger must
# hand the row back (OLD for a delete, NEW for an update) or Postgres silently skips it.
GUARD_FUNCTION = """
    CREATE FUNCTION audit_log_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF current_setting('cradle.audit_retention', true) IS DISTINCT FROM 'on' THEN
            RAISE EXCEPTION 'audit_log entries cannot be changed or deleted';
        END IF;
        IF TG_LEVEL = 'STATEMENT' THEN
            RETURN NULL;
        ELSIF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END;
    $$
"""

ORIGINAL_FUNCTION = """
    CREATE FUNCTION audit_log_is_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION 'audit_log entries cannot be changed or deleted';
    END;
    $$
"""


def upgrade() -> None:
    """Where a shared label came from (DailyMed set id and version), the search index rebuild state, the
    next embedding column a rebuild fills, the city, browser and OS of each audit entry, and an audit
    guard the retention job alone can pass."""
    op.add_column("documents", sa.Column("source_kind", sa.String(20), nullable=True))
    op.add_column("documents", sa.Column("source_ref", sa.String(64), nullable=True))
    op.add_column("documents", sa.Column("source_version", sa.String(20), nullable=True))
    # One shared document per DailyMed set id, held by the database so two imports at once cannot both win.
    op.create_index(
        "documents_shared_source",
        "documents",
        ["source_kind", "source_ref"],
        unique=True,
        postgresql_where=sa.text("visibility = 'shared' AND source_ref IS NOT NULL"),
    )

    op.add_column("chunks", sa.Column("embedding_next", Vector(EMBED_DIMENSIONS), nullable=True))
    op.create_table(
        "index_builds",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("actor_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("reason", sa.String(300), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("done", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.String(300), nullable=True),
        sa.CheckConstraint("status IN ('running', 'finished', 'failed')", name="index_builds_status"),
    )
    op.create_index("index_builds_started", "index_builds", ["started_at"])
    op.create_table(
        "index_state",
        sa.Column("id", sa.SmallInteger(), primary_key=True),
        sa.Column("live_model", sa.String(100), nullable=True),
        sa.Column("building_model", sa.String(100), nullable=True),
        sa.Column(
            "build_id", sa.UUID(), sa.ForeignKey("index_builds.id", ondelete="SET NULL"), nullable=True
        ),
        sa.CheckConstraint("id = 1", name="index_state_single_row"),
    )
    # The live model is whatever the stored passages were embedded with; null on an empty database, where
    # the first ingest records the model it used.
    op.execute("""
        INSERT INTO index_state (id, live_model)
        SELECT 1, (SELECT embed_model FROM documents WHERE embed_model IS NOT NULL
                   ORDER BY created_at DESC LIMIT 1)
    """)

    op.add_column("audit_log", sa.Column("city", sa.String(80), nullable=True))
    op.add_column("audit_log", sa.Column("browser", sa.String(30), nullable=True))
    op.add_column("audit_log", sa.Column("os", sa.String(30), nullable=True))

    op.execute("DROP TRIGGER IF EXISTS audit_log_append_only ON audit_log")
    op.execute("DROP FUNCTION IF EXISTS audit_log_is_append_only()")
    op.execute(GUARD_FUNCTION)
    op.execute("""
        CREATE TRIGGER audit_log_guard_rows BEFORE UPDATE OR DELETE ON audit_log
        FOR EACH ROW EXECUTE FUNCTION audit_log_guard()
    """)
    op.execute("""
        CREATE TRIGGER audit_log_guard_truncate BEFORE TRUNCATE ON audit_log
        FOR EACH STATEMENT EXECUTE FUNCTION audit_log_guard()
    """)


def downgrade() -> None:
    """Drops both guard triggers and their function and puts back the 0001 trigger, which refuses every
    change with no exception, so the log is never left unguarded."""
    op.execute("DROP TRIGGER IF EXISTS audit_log_guard_truncate ON audit_log")
    op.execute("DROP TRIGGER IF EXISTS audit_log_guard_rows ON audit_log")
    op.execute("DROP FUNCTION IF EXISTS audit_log_guard()")
    op.execute(ORIGINAL_FUNCTION)
    op.execute("""
        CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_log
        FOR EACH STATEMENT EXECUTE FUNCTION audit_log_is_append_only()
    """)
    # Dropping columns rewrites no rows, so the 0001 trigger does not fire here.
    op.drop_column("audit_log", "os")
    op.drop_column("audit_log", "browser")
    op.drop_column("audit_log", "city")
    op.drop_table("index_state")
    op.drop_index("index_builds_started", table_name="index_builds")
    op.drop_table("index_builds")
    op.drop_column("chunks", "embedding_next")
    op.drop_index("documents_shared_source", table_name="documents")
    op.drop_column("documents", "source_version")
    op.drop_column("documents", "source_ref")
    op.drop_column("documents", "source_kind")
