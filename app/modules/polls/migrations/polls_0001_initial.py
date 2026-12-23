"""polls initial: polls, their recipients, answers, counts and Telegram messages

Revision ID: polls_0001
Revises:
Create Date: 2026-12-22 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "polls_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("polls",)
depends_on: str | Sequence[str] | None = ("athletes_0001",)

BUSINESS = (
    ("created_at", sa.DateTime(timezone=True), False),
    ("updated_at", sa.DateTime(timezone=True), False),
    ("created_by", sa.String(length=26), True),
    ("updated_by", sa.String(length=26), True),
    ("deleted_at", sa.DateTime(timezone=True), True),
    ("deleted_by", sa.String(length=26), True),
)


def _table(name: str, *columns: sa.Column, business: bool = False) -> None:
    """A table of the club; one with ``poll_id`` or ``athlete_id`` belongs to them."""
    names = {c.name for c in columns}
    extra = [sa.Column(n, type_, nullable=null) for n, type_, null in BUSINESS] if business else []
    foreign = [("club_id", "club", "RESTRICT")]
    foreign += [(f"{t}_id", t, "CASCADE") for t in ("poll", "athlete") if f"{t}_id" in names]
    op.create_table(
        name,
        *columns,
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("club_id", sa.String(length=26), nullable=False),
        *extra,
        *(
            sa.ForeignKeyConstraint(
                [column], [f"{table}.id"], name=op.f(f"fk_{name}_{column}_{table}"), ondelete=rule
            )
            for column, table, rule in foreign
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{name}")),
    )
    op.create_index(op.f(f"ix_{name}_club_id"), name, ["club_id"], unique=False)
    if "athlete_id" in names:
        op.create_index(op.f(f"ix_{name}_athlete_id"), name, ["athlete_id"], unique=False)


def _id(name: str) -> sa.Column:
    return sa.Column(name, sa.String(length=26), nullable=False)


def upgrade() -> None:
    _table(
        "poll",
        sa.Column("broadcast_id", sa.String(length=26), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("subject", sa.String(length=120), nullable=True),
        sa.Column("subject_on", sa.Date(), nullable=True),
        sa.Column("question", sa.String(length=300), nullable=False),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.Column("multiple", sa.Boolean(), nullable=False),
        sa.Column("anonymous", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("closes_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        business=True,
    )
    op.create_index("ix_poll_status_closes", "poll", ["status", "closes_at"], unique=False)
    op.create_index("ux_poll_broadcast", "poll", ["broadcast_id"], unique=True)
    _table(
        "poll_recipient",
        _id("poll_id"),
        _id("athlete_id"),
        sa.Column("answered", sa.Boolean(), nullable=False),
    )
    op.create_index("ux_poll_recipient", "poll_recipient", ["poll_id", "athlete_id"], unique=True)
    _table(
        "poll_answer",
        _id("poll_id"),
        _id("athlete_id"),
        sa.Column("choices", sa.JSON(), nullable=False),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column("source_id", sa.String(length=26), nullable=True),
        business=True,
    )
    op.create_index("ux_poll_answer", "poll_answer", ["poll_id", "athlete_id"], unique=True)
    _table(
        "poll_tally",
        _id("poll_id"),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("votes", sa.Integer(), nullable=False),
    )
    op.create_index("ux_poll_tally", "poll_tally", ["poll_id", "channel", "position"], unique=True)
    _table(
        "poll_message",
        _id("poll_id"),
        _id("athlete_id"),
        sa.Column("chat_id", sa.String(length=32), nullable=False),
        sa.Column("message_id", sa.Integer(), nullable=True),
        sa.Column("tg_poll_id", sa.String(length=64), nullable=True),
        sa.Column("unconfirmed", sa.Boolean(), nullable=False),
        sa.Column("self_closing", sa.Boolean(), nullable=False),
        sa.Column("live", sa.Boolean(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
    )
    op.create_index(
        "ux_poll_message", "poll_message", ["poll_id", "athlete_id", "chat_id"], unique=True
    )
    op.create_index("ux_poll_message_tg_poll", "poll_message", ["tg_poll_id"], unique=True)
    op.create_index("ix_poll_message_live", "poll_message", ["live"], unique=False)


def downgrade() -> None:
    for name in ("poll_message", "poll_tally", "poll_answer", "poll_recipient", "poll"):
        op.drop_table(name)
