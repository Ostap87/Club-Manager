"""attention initial: what a person postponed or marked as solved

Revision ID: attention_0001
Revises:
Create Date: 2026-12-22 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "attention_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("attention",)
depends_on: str | Sequence[str] | None = ("core_0001",)

TABLE = "attention_mark"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("user_id", sa.String(length=26), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("item_key", sa.String(length=120), nullable=False),
        sa.Column("occurrence", sa.String(length=32), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("until", sa.Date(), nullable=True),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=26), nullable=True),
        sa.Column("updated_by", sa.String(length=26), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.String(length=26), nullable=True),
        sa.Column("club_id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_attention_mark_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["user.id"],
            name=op.f("fk_attention_mark_user_id_user"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_attention_mark")),
        sa.UniqueConstraint(
            "club_id", "user_id", "source", "item_key", name=op.f("uq_attention_mark_club_id")
        ),
    )
    op.create_index(op.f("ix_attention_mark_club_id"), TABLE, ["club_id"], unique=False)
    op.create_index(op.f("ix_attention_mark_user_id"), TABLE, ["user_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_attention_mark_user_id"), table_name=TABLE)
    op.drop_index(op.f("ix_attention_mark_club_id"), table_name=TABLE)
    op.drop_table(TABLE)
