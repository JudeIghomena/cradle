"""eval run status: answer evaluations started in netops (4.5)

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-13

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """A run is inserted as 'running' when an admin starts it and updated to 'done' or 'error' by the one
    background worker. Rows written before this migration are finished runs, so they default to 'done'.
    started_by is set null when that admin account is removed; the run stays. heartbeat_at is set when the
    run starts and on every progress update, so startup recovery can tell a dead worker after 10 minutes."""
    op.add_column("eval_runs", sa.Column("status", sa.String(10), server_default="done", nullable=False))
    op.add_column(
        "eval_runs",
        sa.Column("started_by", sa.UUID(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column("eval_runs", sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("eval_runs", sa.Column("error", sa.String(300), nullable=True))
    op.add_column("eval_runs", sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint("eval_runs_status", "eval_runs", "status IN ('running', 'done', 'error')")
    op.create_index("eval_runs_kind_created", "eval_runs", ["kind", "created_at"])


def downgrade() -> None:
    """Drops the run status columns; stored metrics stay."""
    op.drop_index("eval_runs_kind_created", table_name="eval_runs")
    op.drop_constraint("eval_runs_status", "eval_runs", type_="check")
    op.drop_column("eval_runs", "heartbeat_at")
    op.drop_column("eval_runs", "error")
    op.drop_column("eval_runs", "finished_at")
    op.drop_column("eval_runs", "started_by")
    op.drop_column("eval_runs", "status")
