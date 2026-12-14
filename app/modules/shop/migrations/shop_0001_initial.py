"""shop initial: the catalogue and the requests to order

Revision ID: shop_0001
Revises:
Create Date: 2026-12-15 09:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "shop_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("shop",)
depends_on: str | Sequence[str] | None = ("athletes_0001",)

BUSINESS = (
    ("id", sa.String(length=26), False),
    ("created_at", sa.DateTime(timezone=True), False),
    ("updated_at", sa.DateTime(timezone=True), False),
    ("created_by", sa.String(length=26), True),
    ("updated_by", sa.String(length=26), True),
    ("deleted_at", sa.DateTime(timezone=True), True),
    ("deleted_by", sa.String(length=26), True),
    ("club_id", sa.String(length=26), False),
)


def _business() -> list[sa.Column]:
    return [sa.Column(name, type_, nullable=nullable) for name, type_, nullable in BUSINESS]


def upgrade() -> None:
    op.create_table(
        "shop_item",
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("category", sa.String(length=24), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("price", sa.Numeric(precision=10, scale=2), nullable=True),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("sizes", sa.String(length=200), nullable=True),
        sa.Column("availability", sa.String(length=16), nullable=False),
        sa.Column("photo_key", sa.String(length=255), nullable=True),
        sa.Column("photo_thumb_key", sa.String(length=255), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        *_business(),
        sa.ForeignKeyConstraint(
            ["club_id"], ["club.id"], name=op.f("fk_shop_item_club_id_club"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_shop_item")),
    )
    op.create_index(op.f("ix_shop_item_club_id"), "shop_item", ["club_id"], unique=False)
    op.create_table(
        "shop_order",
        sa.Column("item_id", sa.String(length=26), nullable=True),
        sa.Column("item_name", sa.String(length=160), nullable=False),
        sa.Column("athlete_id", sa.String(length=26), nullable=True),
        sa.Column("customer", sa.String(length=160), nullable=True),
        sa.Column("size", sa.String(length=40), nullable=True),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("price", sa.Numeric(precision=10, scale=2), nullable=True),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("paid", sa.Boolean(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        *_business(),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["shop_item.id"],
            name=op.f("fk_shop_order_item_id_shop_item"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["athlete_id"],
            ["athlete.id"],
            name=op.f("fk_shop_order_athlete_id_athlete"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"], ["club.id"], name=op.f("fk_shop_order_club_id_club"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_shop_order")),
    )
    op.create_index(op.f("ix_shop_order_athlete_id"), "shop_order", ["athlete_id"], unique=False)
    op.create_index(op.f("ix_shop_order_club_id"), "shop_order", ["club_id"], unique=False)
    op.create_index("ix_shop_order_club_status", "shop_order", ["club_id", "status"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_shop_order_club_status", table_name="shop_order")
    op.drop_index(op.f("ix_shop_order_club_id"), table_name="shop_order")
    op.drop_index(op.f("ix_shop_order_athlete_id"), table_name="shop_order")
    op.drop_table("shop_order")
    op.drop_index(op.f("ix_shop_item_club_id"), table_name="shop_item")
    op.drop_table("shop_item")
