"""groups: a limit of places in a group and the waiting list

Revision ID: groups_0003
Revises: groups_0002
Create Date: 2026-12-17 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "groups_0003"
down_revision: str | Sequence[str] | None = "groups_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Empty means "no limit": nothing changes for the groups that exist.
    op.add_column("training_group", sa.Column("capacity", sa.Integer(), nullable=True))
    op.create_table(
        "training_group_waitlist",
        sa.Column("group_id", sa.String(length=26), nullable=False),
        sa.Column("athlete_id", sa.String(length=26), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("added_on", sa.Date(), nullable=False),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column("ended_on", sa.Date(), nullable=True),
        sa.Column("outcome", sa.String(length=16), nullable=True),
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
            name=op.f("fk_training_group_waitlist_group_id_training_group"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["athlete_id"],
            ["athlete.id"],
            name=op.f("fk_training_group_waitlist_athlete_id_athlete"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_training_group_waitlist_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_training_group_waitlist")),
    )
    op.create_index(
        op.f("ix_training_group_waitlist_group_id"),
        "training_group_waitlist",
        ["group_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_training_group_waitlist_athlete_id"),
        "training_group_waitlist",
        ["athlete_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_training_group_waitlist_club_id"),
        "training_group_waitlist",
        ["club_id"],
        unique=False,
    )
    op.create_index(
        "ux_training_group_waitlist_live",
        "training_group_waitlist",
        ["group_id", "athlete_id"],
        unique=True,
        sqlite_where=sa.text("ended_on IS NULL AND deleted_at IS NULL"),
        postgresql_where=sa.text("ended_on IS NULL AND deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ux_training_group_waitlist_live", table_name="training_group_waitlist")
    op.drop_index(op.f("ix_training_group_waitlist_club_id"), table_name="training_group_waitlist")
    op.drop_index(
        op.f("ix_training_group_waitlist_athlete_id"), table_name="training_group_waitlist"
    )
    op.drop_index(op.f("ix_training_group_waitlist_group_id"), table_name="training_group_waitlist")
    op.drop_table("training_group_waitlist")
    op.drop_column("training_group", "capacity")
