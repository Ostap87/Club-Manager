"""sign-in protection: known devices, a repeated confirmation, the start of two-step sign-in

``known_device``: browsers an account signed in from (a hash of a random cookie).
``user_session.confirmed_at``: when the person last confirmed who they are; empty for the
sessions that are open now, which go on working and are asked at the first action that
needs it; ``device_id``: the browser that signed in. ``installation_mark``: the moment of
this upgrade under ``second_step``; the 14 days administrators have to set up two-step
sign-in are counted from it. ``user_session.failed_confirms``: wrong passwords typed
inside a session. ``user.totp_next_secret``: the key of a new phone until its first right
code. ``sign_in_change``: what was changed in the sign-in data and from which device.

Native ADD COLUMN / DROP COLUMN only: no table is rebuilt, no row is changed. The
downgrade forgets the devices and the moment, nothing else.

Revision ID: core_0023
Revises: core_0022
Create Date: 2026-12-23 15:00:00
"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "core_0023"
down_revision: str | Sequence[str] | None = "core_0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "user_session", sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("user_session", sa.Column("device_id", sa.String(length=26), nullable=True))
    op.add_column(
        "user_session",
        sa.Column("failed_confirms", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "user_session", sa.Column("failed_confirm_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("user", sa.Column("totp_next_secret", sa.String(length=255), nullable=True))
    op.create_table(
        "sign_in_change",
        sa.Column("user_id", sa.String(length=26), nullable=False),
        sa.Column("device_id", sa.String(length=26), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("before", sa.String(length=255), nullable=True),
        sa.Column("after", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["user.id"],
            name=op.f("fk_sign_in_change_user_id_user"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sign_in_change")),
    )
    op.create_index(op.f("ix_sign_in_change_user_id"), "sign_in_change", ["user_id"], unique=False)
    op.create_table(
        "known_device",
        sa.Column("user_id", sa.String(length=26), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=60), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sign_ins", sa.Integer(), nullable=False),
        sa.Column("noticed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("alarm_hash", sa.String(length=64), nullable=True),
        sa.Column("alarm_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["user.id"],
            name=op.f("fk_known_device_user_id_user"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_known_device")),
        sa.UniqueConstraint("user_id", "token_hash", name=op.f("uq_known_device_user_id")),
        sa.UniqueConstraint("alarm_hash", name=op.f("uq_known_device_alarm_hash")),
    )
    op.create_index(op.f("ix_known_device_user_id"), "known_device", ["user_id"], unique=False)
    mark = op.create_table(
        "installation_mark",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_installation_mark")),
    )
    op.bulk_insert(mark, [{"key": "second_step", "at": datetime.now(UTC)}])


def downgrade() -> None:
    op.drop_table("installation_mark")
    op.drop_index(op.f("ix_known_device_user_id"), table_name="known_device")
    op.drop_table("known_device")
    op.drop_index(op.f("ix_sign_in_change_user_id"), table_name="sign_in_change")
    op.drop_table("sign_in_change")
    op.drop_column("user", "totp_next_secret")
    op.drop_column("user_session", "failed_confirm_at")
    op.drop_column("user_session", "failed_confirms")
    op.drop_column("user_session", "device_id")
    op.drop_column("user_session", "confirmed_at")
