"""club page: description, history and contacts of the club

Revision ID: clubinfo_0001
Revises:
Create Date: 2026-12-14 00:10:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "clubinfo_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("clubinfo",)
depends_on: str | Sequence[str] | None = ("core_0001",)


def upgrade() -> None:
    op.create_table(
        "club_info",
        sa.Column("about", sa.Text(), nullable=True),
        sa.Column("history", sa.Text(), nullable=True),
        sa.Column("address", sa.String(length=300), nullable=True),
        sa.Column("phone", sa.String(length=64), nullable=True),
        sa.Column("phone2", sa.String(length=64), nullable=True),
        sa.Column("email", sa.String(length=254), nullable=True),
        sa.Column("website", sa.String(length=300), nullable=True),
        sa.Column("telegram", sa.String(length=300), nullable=True),
        sa.Column("instagram", sa.String(length=300), nullable=True),
        sa.Column("facebook", sa.String(length=300), nullable=True),
        sa.Column("youtube", sa.String(length=300), nullable=True),
        sa.Column("viber", sa.String(length=64), nullable=True),
        sa.Column("contacts", sa.JSON(), nullable=False),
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
            name=op.f("fk_club_info_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_club_info")),
        sa.UniqueConstraint("club_id", name=op.f("uq_club_info_club_id")),
    )
    op.create_index(op.f("ix_club_info_club_id"), "club_info", ["club_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_club_info_club_id"), table_name="club_info")
    op.drop_table("club_info")
