"""portal admins, profile photos and audit lookups by target

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-13

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Admins added in netops by an owner (owners stay in ADMIN_EMAILS). Removed grants are kept for the
    audit trail, so the email is unique only among grants still active. Profile photo columns on users,
    and an index for the person page's list of admin actions on one account."""
    op.create_table(
        "admin_grants",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("added_by", sa.UUID(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("removed_by", sa.UUID(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=True),
        sa.CheckConstraint("email = lower(email)", name="admin_grants_email_lower"),
    )
    op.create_index(
        "admin_grants_active_email",
        "admin_grants",
        ["email"],
        unique=True,
        postgresql_where=sa.text("removed_at IS NULL"),
    )
    op.add_column("users", sa.Column("avatar_key", sa.String(100), nullable=True))
    op.add_column("users", sa.Column("avatar_updated_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("audit_log_target", "audit_log", ["target_type", "target_id", "created_at"])


def downgrade() -> None:
    """Drops portal admins (only ADMIN_EMAILS can then sign in on netops) and the photo columns. Stored
    photos stay in R2 under avatars/ until deleted by hand."""
    op.drop_index("audit_log_target", table_name="audit_log")
    op.drop_column("users", "avatar_updated_at")
    op.drop_column("users", "avatar_key")
    op.drop_index("admin_grants_active_email", table_name="admin_grants")
    op.drop_table("admin_grants")
