"""groups initial: training groups, their members and weekly slots

Revision ID: groups_0001
Revises:
Create Date: 2026-12-14 20:10:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "groups_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("groups",)
# Groups belong to a member club (athletes_0002) and name the group whose roster an
# attendance session used (attendance_0002).
depends_on: str | Sequence[str] | None = ("athletes_0002", "attendance_0002")


def upgrade() -> None:
    op.create_table(
        "training_group",
        sa.Column("member_club_id", sa.String(length=26), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("discipline_id", sa.String(length=26), nullable=True),
        sa.Column("coach_user_id", sa.String(length=26), nullable=True),
        sa.Column("color", sa.String(length=16), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=26), nullable=True),
        sa.Column("updated_by", sa.String(length=26), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.String(length=26), nullable=True),
        sa.Column("club_id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["member_club_id"],
            ["member_club.id"],
            name=op.f("fk_training_group_member_club_id_member_club"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["discipline_id"],
            ["discipline.id"],
            name=op.f("fk_training_group_discipline_id_discipline"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["coach_user_id"],
            ["user.id"],
            name=op.f("fk_training_group_coach_user_id_user"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_training_group_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_training_group")),
    )
    op.create_index(op.f("ix_training_group_club_id"), "training_group", ["club_id"], unique=False)
    op.create_table(
        "training_group_member",
        sa.Column("group_id", sa.String(length=26), nullable=False),
        sa.Column("athlete_id", sa.String(length=26), nullable=False),
        sa.Column("joined_on", sa.Date(), nullable=False),
        sa.Column("left_on", sa.Date(), nullable=True),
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
            name=op.f("fk_training_group_member_group_id_training_group"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["athlete_id"],
            ["athlete.id"],
            name=op.f("fk_training_group_member_athlete_id_athlete"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_training_group_member_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_training_group_member")),
    )
    op.create_index(
        op.f("ix_training_group_member_group_id"),
        "training_group_member",
        ["group_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_training_group_member_athlete_id"),
        "training_group_member",
        ["athlete_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_training_group_member_club_id"), "training_group_member", ["club_id"], unique=False
    )
    op.create_index(
        "ux_training_group_member_live",
        "training_group_member",
        ["group_id", "athlete_id"],
        unique=True,
        sqlite_where=sa.text("left_on IS NULL AND deleted_at IS NULL"),
        postgresql_where=sa.text("left_on IS NULL AND deleted_at IS NULL"),
    )
    op.create_table(
        "training_slot",
        sa.Column("group_id", sa.String(length=26), nullable=False),
        sa.Column("weekday", sa.SmallInteger(), nullable=False),
        sa.Column("starts_at", sa.String(length=5), nullable=False),
        sa.Column("ends_at", sa.String(length=5), nullable=False),
        sa.Column("place", sa.String(length=120), nullable=True),
        sa.Column("started_on", sa.Date(), nullable=False),
        sa.Column("ended_on", sa.Date(), nullable=True),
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
            name=op.f("fk_training_slot_group_id_training_group"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_training_slot_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_training_slot")),
    )
    op.create_index(op.f("ix_training_slot_group_id"), "training_slot", ["group_id"], unique=False)
    op.create_index(op.f("ix_training_slot_club_id"), "training_slot", ["club_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_training_slot_club_id"), table_name="training_slot")
    op.drop_index(op.f("ix_training_slot_group_id"), table_name="training_slot")
    op.drop_table("training_slot")
    op.drop_index("ux_training_group_member_live", table_name="training_group_member")
    op.drop_index(op.f("ix_training_group_member_club_id"), table_name="training_group_member")
    op.drop_index(op.f("ix_training_group_member_athlete_id"), table_name="training_group_member")
    op.drop_index(op.f("ix_training_group_member_group_id"), table_name="training_group_member")
    op.drop_table("training_group_member")
    op.drop_index(op.f("ix_training_group_club_id"), table_name="training_group")
    op.drop_table("training_group")
