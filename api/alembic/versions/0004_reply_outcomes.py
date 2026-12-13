"""reply and clarify outcomes

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-12

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = "outcome IS NULL OR outcome IN ('answered', 'refused', 'flagged', 'error')"
NEW = "outcome IS NULL OR outcome IN ('answered', 'refused', 'flagged', 'error', 'reply', 'clarify')"


def upgrade() -> None:
    """Greetings, help and thanks are stored as "reply"; a "which label do you mean" card as "clarify"."""
    op.drop_constraint("messages_outcome", "messages", type_="check")
    op.create_check_constraint("messages_outcome", "messages", NEW)


def downgrade() -> None:
    """Rows with the new outcomes become errors first, so the old check can be restored."""
    op.execute("UPDATE messages SET outcome = 'error' WHERE outcome IN ('reply', 'clarify')")
    op.drop_constraint("messages_outcome", "messages", type_="check")
    op.create_check_constraint("messages_outcome", "messages", OLD)
