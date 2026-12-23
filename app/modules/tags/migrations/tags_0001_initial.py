"""tags initial: the club's tags and the athletes who have them

Revision ID: tags_0001
Revises:
Create Date: 2026-12-22 21:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "tags_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("tags",)
depends_on: str | Sequence[str] | None = ("athletes_0001",)


def upgrade() -> None:
    op.create_table(
        "athlete_tag",
        sa.Column("name", sa.String(length=40), nullable=False),
        sa.Column("color", sa.String(length=16), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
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
            ["club_id"], ["club.id"], name=op.f("fk_athlete_tag_club_id_club"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_athlete_tag")),
    )
    op.create_index(op.f("ix_athlete_tag_club_id"), "athlete_tag", ["club_id"], unique=False)
    op.create_table(
        "athlete_tag_link",
        sa.Column("athlete_id", sa.String(length=26), nullable=False),
        sa.Column("tag_id", sa.String(length=26), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("club_id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["athlete_id"],
            ["athlete.id"],
            name=op.f("fk_athlete_tag_link_athlete_id_athlete"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tag_id"],
            ["athlete_tag.id"],
            name=op.f("fk_athlete_tag_link_tag_id_athlete_tag"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_athlete_tag_link_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_athlete_tag_link")),
    )
    op.create_index(
        "uq_athlete_tag_link", "athlete_tag_link", ["athlete_id", "tag_id"], unique=True
    )
    op.create_index(op.f("ix_athlete_tag_link_tag_id"), "athlete_tag_link", ["tag_id"])
    op.create_index(op.f("ix_athlete_tag_link_club_id"), "athlete_tag_link", ["club_id"])


def downgrade() -> None:
    op.drop_table("athlete_tag_link")
    op.drop_table("athlete_tag")
