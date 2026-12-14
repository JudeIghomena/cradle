"""library entries, ingest progress and section counts

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-12

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Shared labels become a catalogue: each user account sees the ones in its library.

    Backfill: every existing user account gets every existing ready shared document, so nobody loses access
    on deploy. Ready documents get their section count from their stored passages, the same count the
    ingest job stores for new ones (distinct section and heading pairs that have a heading).
    """
    op.create_table(
        "library_entries",
        sa.Column("user_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "document_id", sa.UUID(), sa.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "document_id"),
    )
    op.create_index("library_entries_document", "library_entries", ["document_id"])
    op.add_column("documents", sa.Column("pages_done", sa.Integer(), nullable=True))
    op.add_column("documents", sa.Column("processing_started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("documents", sa.Column("section_count", sa.Integer(), nullable=True))
    op.execute(
        """
        INSERT INTO library_entries (user_id, document_id)
        SELECT u.id, d.id FROM users u CROSS JOIN documents d
        WHERE u.kind = 'user' AND d.visibility = 'shared' AND d.status = 'ready'
        """
    )
    op.execute(
        """
        UPDATE documents SET section_count = coalesce(
            (SELECT count(*) FROM (
                SELECT DISTINCT c.section, c.heading FROM chunks c
                WHERE c.document_id = documents.id AND c.heading IS NOT NULL
            ) AS headed),
            0)
        WHERE status = 'ready'
        """
    )


def downgrade() -> None:
    """Drops the entries: shared documents are then visible to every user again (the 0005 rule)."""
    op.drop_column("documents", "section_count")
    op.drop_column("documents", "processing_started_at")
    op.drop_column("documents", "pages_done")
    op.drop_index("library_entries_document", table_name="library_entries")
    op.drop_table("library_entries")
