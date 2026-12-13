"""telegram_hub: schedule on request (/events) and questions from group members (/ask)

Only native ADD COLUMN and a new table: no table is rebuilt.

Revision ID: telegram_hub_0002
Revises: telegram_hub_0001
Create Date: 2026-12-13 12:40:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "telegram_hub_0002"
down_revision: str | Sequence[str] | None = "telegram_hub_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tg_chat",
        sa.Column("schedule_mode", sa.String(length=16), nullable=False, server_default="off"),
    )
    op.add_column(
        "tg_chat",
        sa.Column("allow_requests", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("tg_post", sa.Column("reply_to_message_id", sa.Integer(), nullable=True))
    op.create_table(
        "tg_request",
        sa.Column("chat_ref_id", sa.String(length=26), nullable=False),
        sa.Column("tg_message_id", sa.Integer(), nullable=True),
        sa.Column("sender_name", sa.String(length=200), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("answered_by", sa.String(length=26), nullable=True),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("post_id", sa.String(length=26), nullable=True),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("club_id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["chat_ref_id"],
            ["tg_chat.id"],
            name=op.f("fk_tg_request_chat_ref_id_tg_chat"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"], ["club.id"], name=op.f("fk_tg_request_club_id_club"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tg_request")),
    )
    op.create_index(op.f("ix_tg_request_club_id"), "tg_request", ["club_id"], unique=False)
    op.create_index("ix_tg_request_chat_status", "tg_request", ["chat_ref_id", "status"])


def downgrade() -> None:
    op.drop_index("ix_tg_request_chat_status", table_name="tg_request")
    op.drop_index(op.f("ix_tg_request_club_id"), table_name="tg_request")
    op.drop_table("tg_request")
    op.drop_column("tg_post", "reply_to_message_id")
    op.drop_column("tg_chat", "allow_requests")
    op.drop_column("tg_chat", "schedule_mode")
