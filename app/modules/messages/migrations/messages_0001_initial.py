"""messages initial: threads with the cabinets and announcements

Revision ID: messages_0001
Revises:
Create Date: 2026-12-15 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "messages_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("messages",)
depends_on: str | Sequence[str] | None = ("athletes_0001",)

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


def _business() -> list[sa.Column]:
    return [sa.Column(name, type_, nullable=nullable) for name, type_, nullable in BUSINESS]


def upgrade() -> None:
    op.create_table(
        "cabinet_message",
        sa.Column("athlete_id", sa.String(length=26), nullable=False),
        sa.Column("author_user_id", sa.String(length=26), nullable=True),
        sa.Column("author_name", sa.String(length=200), nullable=False),
        sa.Column("from_staff", sa.Boolean(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        *_business(),
        sa.ForeignKeyConstraint(
            ["athlete_id"],
            ["athlete.id"],
            name=op.f("fk_cabinet_message_athlete_id_athlete"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["author_user_id"],
            ["user.id"],
            name=op.f("fk_cabinet_message_author_user_id_user"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_cabinet_message_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cabinet_message")),
    )
    op.create_index(
        op.f("ix_cabinet_message_athlete_id"), "cabinet_message", ["athlete_id"], unique=False
    )
    op.create_index(
        op.f("ix_cabinet_message_club_id"), "cabinet_message", ["club_id"], unique=False
    )
    op.create_index(
        "ix_cabinet_message_thread",
        "cabinet_message",
        ["club_id", "athlete_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "cabinet_announcement",
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("audience", sa.String(length=16), nullable=False),
        sa.Column("audience_id", sa.String(length=26), nullable=True),
        sa.Column("author_name", sa.String(length=200), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        *_business(),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_cabinet_announcement_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cabinet_announcement")),
    )
    op.create_index(
        op.f("ix_cabinet_announcement_club_id"), "cabinet_announcement", ["club_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_cabinet_announcement_club_id"), table_name="cabinet_announcement")
    op.drop_table("cabinet_announcement")
    op.drop_index("ix_cabinet_message_thread", table_name="cabinet_message")
    op.drop_index(op.f("ix_cabinet_message_club_id"), table_name="cabinet_message")
    op.drop_index(op.f("ix_cabinet_message_athlete_id"), table_name="cabinet_message")
    op.drop_table("cabinet_message")
