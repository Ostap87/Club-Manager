"""shop: several things in one order, the day and the way of payment, more photos of an item

Revision ID: shop_0004
Revises: shop_0003
Create Date: 2026-12-24 15:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "shop_0004"
down_revision: str | Sequence[str] | None = "shop_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _business() -> list[sa.Column]:
    return [
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=26), nullable=True),
        sa.Column("updated_by", sa.String(length=26), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.String(length=26), nullable=True),
        sa.Column("club_id", sa.String(length=26), nullable=False),
    ]


def _owned(table: str, *columns: tuple[str, str]) -> list[sa.ForeignKeyConstraint]:
    keys = [
        sa.ForeignKeyConstraint(
            ["club_id"], ["club.id"], name=op.f(f"fk_{table}_club_id_club"), ondelete="RESTRICT"
        )
    ]
    for column, other in columns:
        keys.append(
            sa.ForeignKeyConstraint(
                [column],
                [f"{other}.id"],
                name=op.f(f"fk_{table}_{column}_{other}"),
                ondelete="CASCADE",
            )
        )
    return keys


def upgrade() -> None:
    # Nobody is made to guess: an order paid before has no day and no way of payment.
    op.add_column("shop_order", sa.Column("basket_id", sa.String(length=26), nullable=True))
    op.add_column("shop_order", sa.Column("paid_on", sa.Date(), nullable=True))
    op.add_column("shop_order", sa.Column("paid_method", sa.String(length=16), nullable=True))
    op.create_index(op.f("ix_shop_order_basket_id"), "shop_order", ["basket_id"], unique=False)
    op.create_index(
        "ix_shop_order_club_paid_on", "shop_order", ["club_id", "paid_on"], unique=False
    )

    op.create_table(
        "shop_photo",
        sa.Column("item_id", sa.String(length=26), nullable=False),
        sa.Column("photo_key", sa.String(length=255), nullable=False),
        sa.Column("photo_thumb_key", sa.String(length=255), nullable=False),
        sa.Column("photo_sha256", sa.String(length=64), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        *_business(),
        *_owned("shop_photo", ("item_id", "shop_item")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_shop_photo")),
    )
    op.create_index(op.f("ix_shop_photo_club_id"), "shop_photo", ["club_id"], unique=False)
    op.create_index(op.f("ix_shop_photo_item_id"), "shop_photo", ["item_id"], unique=False)

    op.create_table(
        "shop_basket_line",
        sa.Column("user_id", sa.String(length=26), nullable=False),
        sa.Column("item_id", sa.String(length=26), nullable=False),
        sa.Column("size_id", sa.String(length=26), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        *_business(),
        sa.CheckConstraint(
            "quantity >= 1", name=op.f("ck_shop_basket_line_quantity_positive")
        ),
        *_owned(
            "shop_basket_line",
            ("user_id", "user"),
            ("item_id", "shop_item"),
            ("size_id", "shop_size"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_shop_basket_line")),
    )
    for column in ("club_id", "item_id", "size_id"):
        op.create_index(
            op.f(f"ix_shop_basket_line_{column}"), "shop_basket_line", [column], unique=False
        )
    op.create_index(
        "uq_shop_basket_line_user_size", "shop_basket_line", ["user_id", "size_id"], unique=True
    )


def downgrade() -> None:
    """The orders stay, each thing as an order of its own; the older version has no place
    for the day of payment, the baskets and the further photos."""
    op.drop_table("shop_basket_line")
    op.drop_table("shop_photo")
    op.drop_index("ix_shop_order_club_paid_on", table_name="shop_order")
    op.drop_index(op.f("ix_shop_order_basket_id"), table_name="shop_order")
    op.drop_column("shop_order", "paid_method")
    op.drop_column("shop_order", "paid_on")
    op.drop_column("shop_order", "basket_id")
