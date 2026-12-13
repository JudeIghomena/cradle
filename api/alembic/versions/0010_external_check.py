"""external check: the app wide switch, the per person setting and stored checks

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-13

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """App settings changed in netops (a missing row means off), the per person External check setting
    (null follows the app setting), and one stored check per assistant message. The row is inserted as
    'pending' before the paid call (it counts toward the daily cap at once) and updated to 'done' or
    'error' after it. Web text lives only in external_checks.result, never in messages. A check outlives
    its message (set null), so deleting a conversation never hands back that day's checks."""
    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("value", postgresql.JSONB(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_by", sa.UUID(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column("users", sa.Column("external_check", sa.String(8), nullable=True))
    op.create_check_constraint(
        "users_external_check", "users", "external_check IS NULL OR external_check IN ('on', 'off')"
    )
    op.create_table(
        "external_checks",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("user_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "message_id",
            sa.UUID(),
            sa.ForeignKey("messages.id", ondelete="SET NULL"),
            nullable=True,
            unique=True,
        ),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("metrics", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("status IN ('pending', 'done', 'error')", name="external_checks_status"),
    )
    op.create_index("external_checks_user", "external_checks", ["user_id", "created_at"])


def downgrade() -> None:
    """Drops stored checks and both settings; External check is then off for everyone."""
    op.drop_index("external_checks_user", table_name="external_checks")
    op.drop_table("external_checks")
    op.drop_constraint("users_external_check", "users", type_="check")
    op.drop_column("users", "external_check")
    op.drop_table("app_settings")
