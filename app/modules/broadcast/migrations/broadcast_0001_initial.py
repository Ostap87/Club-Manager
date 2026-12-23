"""broadcast initial: broadcasts and their recipients

Revision ID: broadcast_0001
Revises:
Create Date: 2026-12-22 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "broadcast_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("broadcast",)
depends_on: str | Sequence[str] | None = ("athletes_0001", "notifications_0001")

BUSINESS = (
    ("id", sa.String(length=26), False),
    ("created_at", sa.DateTime(timezone=True), False),
    ("updated_at", sa.DateTime(timezone=True), False),
    ("created_by", sa.String(length=26), True),
    ("updated_by", sa.String(length=26), True),
    ("deleted_at", sa.DateTime(timezone=True), True),
    ("deleted_by", sa.String(length=26), True),
    ("club_id", sa.String(length=26), False),
)


def upgrade() -> None:
    op.create_table(
        "broadcast",
        sa.Column("title", sa.String(length=150), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("message_type", sa.String(length=32), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("selection", sa.JSON(), nullable=False),
        sa.Column("audience", sa.String(length=16), nullable=False),
        sa.Column("about_money", sa.Boolean(), nullable=False),
        sa.Column("channels", sa.JSON(), nullable=False),
        sa.Column("text_date", sa.Date(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("confirmed", sa.JSON(), nullable=False),
        sa.Column("sender_id", sa.String(length=26), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.String(length=32), nullable=True),
        *[sa.Column(name, type_, nullable=nullable) for name, type_, nullable in BUSINESS],
        sa.ForeignKeyConstraint(
            ["sender_id"],
            ["user.id"],
            name=op.f("fk_broadcast_sender_id_user"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_broadcast_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_broadcast")),
    )
    op.create_index(op.f("ix_broadcast_club_id"), "broadcast", ["club_id"], unique=False)
    op.create_index(
        "ix_broadcast_status_scheduled", "broadcast", ["status", "scheduled_at"], unique=False
    )
    op.create_table(
        "broadcast_recipient",
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("club_id", sa.String(length=26), nullable=False),
        sa.Column("broadcast_id", sa.String(length=26), nullable=False),
        sa.Column("person_key", sa.String(length=32), nullable=False),
        sa.Column("relation", sa.String(length=8), nullable=False),
        sa.Column("user_id", sa.String(length=26), nullable=True),
        sa.Column("athlete_ids", sa.JSON(), nullable=False),
        sa.Column("channel", sa.String(length=16), nullable=True),
        sa.Column("delivery_id", sa.String(length=26), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["broadcast_id"],
            ["broadcast.id"],
            name=op.f("fk_broadcast_recipient_broadcast_id_broadcast"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_broadcast_recipient_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_broadcast_recipient")),
        sa.UniqueConstraint(
            "broadcast_id", "person_key", name="uq_broadcast_recipient_broadcast_id_person_key"
        ),
    )
    op.create_index(
        op.f("ix_broadcast_recipient_club_id"), "broadcast_recipient", ["club_id"], unique=False
    )
    op.create_index(
        op.f("ix_broadcast_recipient_delivery_id"),
        "broadcast_recipient",
        ["delivery_id"],
        unique=False,
    )
    op.create_index(
        "ix_broadcast_recipient_broadcast_status",
        "broadcast_recipient",
        ["broadcast_id", "status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_broadcast_recipient_broadcast_status", table_name="broadcast_recipient")
    op.drop_index(op.f("ix_broadcast_recipient_delivery_id"), table_name="broadcast_recipient")
    op.drop_index(op.f("ix_broadcast_recipient_club_id"), table_name="broadcast_recipient")
    op.drop_table("broadcast_recipient")
    op.drop_index("ix_broadcast_status_scheduled", table_name="broadcast")
    op.drop_index(op.f("ix_broadcast_club_id"), table_name="broadcast")
    op.drop_table("broadcast")
