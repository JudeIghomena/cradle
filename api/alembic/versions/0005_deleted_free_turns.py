"""free turns in the deleted questions tally

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-12

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Free turns from deleted conversations, so deleting cannot renew the day's free allowance."""
    op.add_column("deleted_questions", sa.Column("free", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    op.drop_column("deleted_questions", "free")
