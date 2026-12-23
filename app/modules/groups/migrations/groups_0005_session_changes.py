"""groups: changes of one training of the schedule (cancelled, moved, a substitute)

Revision ID: groups_0005
Revises: groups_0004
Create Date: 2026-12-22 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "groups_0005"
down_revision: str | Sequence[str] | None = "groups_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "training_session_change"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("group_id", sa.String(length=26), nullable=False),
        sa.Column("slot_id", sa.String(length=26), nullable=False),
        sa.Column("held_on", sa.Date(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("new_date", sa.Date(), nullable=True),
        sa.Column("new_starts_at", sa.String(length=5), nullable=True),
        sa.Column("new_ends_at", sa.String(length=5), nullable=True),
        sa.Column("new_place", sa.String(length=120), nullable=True),
        sa.Column("substitute_user_id", sa.String(length=26), nullable=True),
        sa.Column("reason", sa.String(length=300), nullable=True),
        sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("notified_version", sa.Integer(), nullable=True),
        sa.Column("notified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notified_by", sa.String(length=26), nullable=True),
        sa.Column("notice_text", sa.Text(), nullable=True),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=26), nullable=True),
        sa.Column("updated_by", sa.String(length=26), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.String(length=26), nullable=True),
        sa.Column("club_id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["training_group.id"],
            name=op.f("fk_training_session_change_group_id_training_group"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["slot_id"],
            ["training_slot.id"],
            name=op.f("fk_training_session_change_slot_id_training_slot"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["substitute_user_id"],
            ["user.id"],
            name=op.f("fk_training_session_change_substitute_user_id_user"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_training_session_change_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_training_session_change")),
    )
    for column in ("group_id", "slot_id", "club_id"):
        op.create_index(op.f(f"ix_{TABLE}_{column}"), TABLE, [column], unique=False)
    op.create_index(
        "ux_training_session_change_live",
        TABLE,
        ["slot_id", "held_on"],
        unique=True,
        sqlite_where=sa.text("withdrawn_at IS NULL AND deleted_at IS NULL"),
        postgresql_where=sa.text("withdrawn_at IS NULL AND deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ux_training_session_change_live", table_name=TABLE)
    for column in ("club_id", "slot_id", "group_id"):
        op.drop_index(op.f(f"ix_{TABLE}_{column}"), table_name=TABLE)
    op.drop_table(TABLE)
