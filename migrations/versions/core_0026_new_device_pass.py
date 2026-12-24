"""a link that lets a new browser in over the day's limit, and which devices the limit counts

``device_pass``: a new browser that the day's limit of new devices refused, and the
single-use link sent to the account's address that lets it in; only hashes are kept.
``known_device.counted``: the device takes one of the day's places; false for one that
passed two-step sign-in and after «Це не я» from a known device. Existing devices count.

Revision ID: core_0026
Revises: core_0025
Create Date: 2026-12-24 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "core_0026"
down_revision: str | Sequence[str] | None = "core_0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "known_device",
        sa.Column("counted", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    op.create_table(
        "device_pass",
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("user_id", sa.String(length=26), nullable=False),
        sa.Column("browser_hash", sa.String(length=64), nullable=False),
        sa.Column("link_hash", sa.String(length=64), nullable=True),
        sa.Column("kind", sa.String(length=60), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["user.id"],
            name=op.f("fk_device_pass_user_id_user"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_device_pass")),
        sa.UniqueConstraint("browser_hash", name=op.f("uq_device_pass_browser_hash")),
        sa.UniqueConstraint("link_hash", name=op.f("uq_device_pass_link_hash")),
    )
    op.create_index(op.f("ix_device_pass_user_id"), "device_pass", ["user_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_device_pass_user_id"), table_name="device_pass")
    op.drop_table("device_pass")
    op.drop_column("known_device", "counted")
