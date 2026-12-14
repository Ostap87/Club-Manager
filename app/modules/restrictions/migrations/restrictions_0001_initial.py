"""restrictions initial: injuries and other restrictions of athletes

Revision ID: restrictions_0001
Revises:
Create Date: 2026-12-14 05:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "restrictions_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("restrictions",)
depends_on: str | Sequence[str] | None = ("athletes_0001",)


def upgrade() -> None:
    op.create_table(
        "restriction",
        sa.Column("athlete_id", sa.String(length=26), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("level", sa.String(length=16), nullable=False),
        sa.Column("since", sa.Date(), nullable=False),
        sa.Column("until", sa.Date(), nullable=True),
        sa.Column("closed_on", sa.Date(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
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
            name=op.f("fk_restriction_athlete_id_athlete"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_restriction_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_restriction")),
    )
    op.create_index(op.f("ix_restriction_athlete_id"), "restriction", ["athlete_id"], unique=False)
    op.create_index(op.f("ix_restriction_club_id"), "restriction", ["club_id"], unique=False)
    op.create_index(op.f("ix_restriction_until"), "restriction", ["until"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_restriction_until"), table_name="restriction")
    op.drop_index(op.f("ix_restriction_club_id"), table_name="restriction")
    op.drop_index(op.f("ix_restriction_athlete_id"), table_name="restriction")
    op.drop_table("restriction")
