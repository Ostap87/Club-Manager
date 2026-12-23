"""absence initial: "I will not come" from the personal cabinet

Revision ID: absence_0001
Revises:
Create Date: 2026-12-23 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "absence_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("absence",)
depends_on: str | Sequence[str] | None = ("athletes_0001", "groups_0001")

LIVE = "withdrawn_at IS NULL AND deleted_at IS NULL"


def upgrade() -> None:
    op.create_table(
        "absence_notice",
        sa.Column("athlete_id", sa.String(length=26), nullable=False),
        sa.Column("group_id", sa.String(length=26), nullable=True),
        sa.Column("training", sa.String(length=26), nullable=False),
        sa.Column("starts_at", sa.String(length=5), nullable=True),
        sa.Column("first_on", sa.Date(), nullable=False),
        sa.Column("last_on", sa.Date(), nullable=False),
        sa.Column("reason", sa.String(length=16), nullable=False),
        sa.Column("note", sa.String(length=300), nullable=True),
        sa.Column("author_name", sa.String(length=200), nullable=False),
        sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=26), nullable=True),
        sa.Column("updated_by", sa.String(length=26), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.String(length=26), nullable=True),
        sa.Column("club_id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["athlete_id"],
            ["athlete.id"],
            name=op.f("fk_absence_notice_athlete_id_athlete"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["training_group.id"],
            name=op.f("fk_absence_notice_group_id_training_group"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_absence_notice_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_absence_notice")),
    )
    op.create_index(op.f("ix_absence_notice_athlete_id"), "absence_notice", ["athlete_id"])
    op.create_index(op.f("ix_absence_notice_club_id"), "absence_notice", ["club_id"])
    op.create_index("ix_absence_notice_days", "absence_notice", ["club_id", "first_on", "last_on"])
    op.create_index(
        "ux_absence_notice_live",
        "absence_notice",
        ["athlete_id", "training", "first_on", "last_on"],
        unique=True,
        sqlite_where=sa.text(LIVE),
        postgresql_where=sa.text(LIVE),
    )


def downgrade() -> None:
    op.drop_index("ux_absence_notice_live", table_name="absence_notice")
    op.drop_index("ix_absence_notice_days", table_name="absence_notice")
    op.drop_index(op.f("ix_absence_notice_club_id"), table_name="absence_notice")
    op.drop_index(op.f("ix_absence_notice_athlete_id"), table_name="absence_notice")
    op.drop_table("absence_notice")
