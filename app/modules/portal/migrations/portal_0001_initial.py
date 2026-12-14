"""portal initial: links between user accounts and athletes (the personal cabinet)

Revision ID: portal_0001
Revises:
Create Date: 2026-12-15 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "portal_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("portal",)
depends_on: str | Sequence[str] | None = ("athletes_0001",)


def upgrade() -> None:
    op.create_table(
        "portal_link",
        sa.Column("user_id", sa.String(length=26), nullable=False),
        sa.Column("athlete_id", sa.String(length=26), nullable=False),
        sa.Column("relation", sa.String(length=8), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=26), nullable=True),
        sa.Column("updated_by", sa.String(length=26), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.String(length=26), nullable=True),
        sa.Column("club_id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["user.id"], name=op.f("fk_portal_link_user_id_user"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["athlete_id"],
            ["athlete.id"],
            name=op.f("fk_portal_link_athlete_id_athlete"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"], ["club.id"], name=op.f("fk_portal_link_club_id_club"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_portal_link")),
    )
    op.create_index(op.f("ix_portal_link_user_id"), "portal_link", ["user_id"], unique=False)
    op.create_index(op.f("ix_portal_link_athlete_id"), "portal_link", ["athlete_id"], unique=False)
    op.create_index(op.f("ix_portal_link_club_id"), "portal_link", ["club_id"], unique=False)
    op.create_index(
        "ux_portal_link_live",
        "portal_link",
        ["user_id", "athlete_id"],
        unique=True,
        sqlite_where=sa.text("ended_at IS NULL AND deleted_at IS NULL"),
        postgresql_where=sa.text("ended_at IS NULL AND deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ux_portal_link_live", table_name="portal_link")
    op.drop_index(op.f("ix_portal_link_club_id"), table_name="portal_link")
    op.drop_index(op.f("ix_portal_link_athlete_id"), table_name="portal_link")
    op.drop_index(op.f("ix_portal_link_user_id"), table_name="portal_link")
    op.drop_table("portal_link")
