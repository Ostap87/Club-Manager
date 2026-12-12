"""two factor auth: encrypted TOTP secret, replay guard, recovery codes

Revision ID: core_0003
Revises: core_0002
Create Date: 2026-12-12 14:44:29.192758
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "core_0003"
down_revision: str | Sequence[str] | None = "core_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _sqlite() -> bool:
    return op.get_bind().dialect.name == "sqlite"


def upgrade() -> None:
    op.create_table(
        "user_recovery_code",
        sa.Column("user_id", sa.String(length=26), nullable=False),
        sa.Column("code_hash", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["user.id"],
            name=op.f("fk_user_recovery_code_user_id_user"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_recovery_code")),
    )
    with op.batch_alter_table("user_recovery_code", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_user_recovery_code_user_id"), ["user_id"], unique=False
        )

    # Never rebuild "user" on SQLite: batch mode copies the table and drops the old one,
    # and with foreign keys on (migrations/env.py) the DROP cascades to every table that
    # references user.id ON DELETE CASCADE (club memberships, sessions, grants, profiles,
    # coach assignments...). ADD COLUMN is native, and SQLite does not enforce VARCHAR
    # lengths, so the wider totp_secret needs no change there.
    op.add_column("user", sa.Column("totp_last_step", sa.BigInteger(), nullable=True))
    if not _sqlite():
        op.alter_column(
            "user",
            "totp_secret",
            existing_type=sa.VARCHAR(length=64),
            type_=sa.String(length=255),
            existing_nullable=True,
        )


def downgrade() -> None:
    # Encrypted secrets do not fit the old column and older code cannot read them:
    # downgrading switches 2FA off for everyone (users enable it again after upgrading).
    op.execute(sa.text('UPDATE "user" SET totp_secret = NULL, totp_enabled = false'))
    if _sqlite():
        # Native DROP COLUMN (SQLite 3.35+), no table rebuild: see upgrade().
        op.execute(sa.text('ALTER TABLE "user" DROP COLUMN totp_last_step'))
    else:
        op.alter_column(
            "user",
            "totp_secret",
            existing_type=sa.String(length=255),
            type_=sa.VARCHAR(length=64),
            existing_nullable=True,
        )
        op.drop_column("user", "totp_last_step")

    with op.batch_alter_table("user_recovery_code", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_user_recovery_code_user_id"))

    op.drop_table("user_recovery_code")
