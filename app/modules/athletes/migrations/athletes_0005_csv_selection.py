"""personal selection of athletes for a CSV file

Revision ID: athletes_0005
Revises: athletes_0004
Create Date: 2026-12-13 14:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "athletes_0005"
down_revision: str | Sequence[str] | None = "athletes_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "athlete_basket_item",
        sa.Column("user_id", sa.String(length=26), nullable=False),
        sa.Column("athlete_id", sa.String(length=26), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("club_id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["athlete_id"],
            ["athlete.id"],
            name=op.f("fk_athlete_basket_item_athlete_id_athlete"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_athlete_basket_item_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["user.id"],
            name=op.f("fk_athlete_basket_item_user_id_user"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_athlete_basket_item")),
    )
    op.create_index(
        op.f("ix_athlete_basket_item_athlete_id"), "athlete_basket_item", ["athlete_id"]
    )
    op.create_index(op.f("ix_athlete_basket_item_club_id"), "athlete_basket_item", ["club_id"])
    op.create_index(
        "uq_athlete_basket_item",
        "athlete_basket_item",
        ["user_id", "club_id", "athlete_id"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_athlete_basket_item", table_name="athlete_basket_item")
    op.drop_index(op.f("ix_athlete_basket_item_club_id"), table_name="athlete_basket_item")
    op.drop_index(op.f("ix_athlete_basket_item_athlete_id"), table_name="athlete_basket_item")
    op.drop_table("athlete_basket_item")
