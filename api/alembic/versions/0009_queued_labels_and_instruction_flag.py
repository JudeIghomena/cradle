"""queued shared labels (bulk DailyMed import) and the instruction like passage flag

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-13

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | Sequence[str] | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUSES = "status IN ('queued', 'uploaded', 'processing', 'ready', 'failed')"
OLD_STATUSES = "status IN ('uploaded', 'processing', 'ready', 'failed')"


def upgrade() -> None:
    """A document may wait as queued while a bulk DailyMed import reaches it, and every passage records
    whether its text looks like instructions (set at ingest, never changing the text). Passages stored
    before this revision read as not flagged until their document is reprocessed."""
    op.drop_constraint("documents_status", "documents", type_="check")
    op.create_check_constraint("documents_status", "documents", STATUSES)
    op.add_column(
        "chunks",
        sa.Column("instruction_like", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    """Queued rows never got a file, so they are marked failed before the old status rule returns."""
    op.drop_column("chunks", "instruction_like")
    op.execute("UPDATE documents SET status = 'failed' WHERE status = 'queued'")
    op.drop_constraint("documents_status", "documents", type_="check")
    op.create_check_constraint("documents_status", "documents", OLD_STATUSES)
