"""password reset by e-mail: the account's address and the reset requests

Revision ID: core_0009
Revises: core_0008
Create Date: 2026-12-14 22:00:00

Only ``op.add_column`` / ``op.create_index`` on "user": a batch operation would rebuild
the table on SQLite and cascade-delete its children (see core_0003).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "core_0009"
down_revision: str | Sequence[str] | None = "core_0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("user", sa.Column("email", sa.String(length=254), nullable=True))
    op.create_index(op.f("ix_user_email"), "user", ["email"], unique=False)
    op.create_table(
        "password_reset",
        sa.Column("user_id", sa.String(length=26), nullable=True),
        sa.Column("token_hash", sa.String(length=64), nullable=True),
        sa.Column("ip", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["user.id"],
            name=op.f("fk_password_reset_user_id_user"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_password_reset")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_password_reset_token_hash")),
    )
    op.create_index(
        "ix_password_reset_user_created", "password_reset", ["user_id", "created_at"], unique=False
    )
    op.create_index(
        "ix_password_reset_ip_created", "password_reset", ["ip", "created_at"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_password_reset_ip_created", table_name="password_reset")
    op.drop_index("ix_password_reset_user_created", table_name="password_reset")
    op.drop_table("password_reset")
    op.drop_index(op.f("ix_user_email"), table_name="user")
    # Dropping a column of "user" needs a table rebuild on SQLite (and the cascade that
    # comes with it): there the unused column stays.
    if op.get_context().dialect.name != "sqlite":
        op.drop_column("user", "email")
