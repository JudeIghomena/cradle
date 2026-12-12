"""session epoch

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-12

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Per user counter in every session token, so sign out can end sessions on the server."""
    op.add_column("users", sa.Column("session_epoch", sa.Integer(), server_default="0", nullable=False))


def downgrade() -> None:
    """Drops the counter; existing tokens then fail the epoch claim check and must sign in again."""
    op.drop_column("users", "session_epoch")
