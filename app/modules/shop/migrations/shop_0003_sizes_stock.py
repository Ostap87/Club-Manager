"""shop: sizes as rows of their own with the number left, what is awaited and when, the
history of the number

Revision ID: shop_0003
Revises: shop_0002
Create Date: 2026-12-24 13:00:00
"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

from app.core.ids import new_id

revision: str = "shop_0003"
down_revision: str | Sequence[str] | None = "shop_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LIVE = "deleted_at IS NULL"
SIZES_MAX = 200  # the old column

ITEM = sa.table(
    "shop_item",
    sa.column("id", sa.String),
    sa.column("club_id", sa.String),
    sa.column("sizes", sa.String),
)
ORDER = sa.table(
    "shop_order",
    sa.column("item_id", sa.String),
    sa.column("size", sa.String),
    sa.column("size_id", sa.String),
)
SIZE = sa.table(
    "shop_size",
    sa.column("id", sa.String),
    sa.column("club_id", sa.String),
    sa.column("item_id", sa.String),
    sa.column("name", sa.String),
    sa.column("position", sa.Integer),
    sa.column("stock", sa.Integer),
    sa.column("created_at", sa.DateTime(timezone=True)),
    sa.column("updated_at", sa.DateTime(timezone=True)),
    sa.column("deleted_at", sa.DateTime(timezone=True)),
)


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


def names(text: str | None) -> list[str]:
    """The old line of sizes as rows, each once; one empty name when there were none."""
    found = dict.fromkeys(s.strip() for s in (text or "").split(",") if s.strip())
    return list(found) or [""]


def upgrade() -> None:
    op.create_table(
        "shop_size",
        sa.Column("item_id", sa.String(length=26), nullable=False),
        # As wide as the whole old line: nothing typed before is cut (PostgreSQL would
        # refuse it); the form still takes 20 characters.
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("stock", sa.Integer(), nullable=False),
        sa.Column("availability", sa.String(length=16), nullable=True),
        sa.Column("expected_on", sa.Date(), nullable=True),
        sa.Column("height", sa.String(length=40), nullable=True),
        sa.Column("weight", sa.String(length=40), nullable=True),
        sa.Column("ounces", sa.String(length=40), nullable=True),
        *_business(),
        sa.CheckConstraint("stock >= 0", name=op.f("ck_shop_size_stock_not_negative")),
        sa.ForeignKeyConstraint(
            ["club_id"], ["club.id"], name=op.f("fk_shop_size_club_id_club"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["shop_item.id"],
            name=op.f("fk_shop_size_item_id_shop_item"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_shop_size")),
    )
    op.create_index(op.f("ix_shop_size_club_id"), "shop_size", ["club_id"], unique=False)
    op.create_index(op.f("ix_shop_size_item_id"), "shop_size", ["item_id"], unique=False)
    op.create_index(
        "uq_shop_size_item_name",
        "shop_size",
        ["item_id", "name"],
        unique=True,
        sqlite_where=sa.text(LIVE),
        postgresql_where=sa.text(LIVE),
    )

    bind = op.get_bind()
    now = datetime.now(UTC)
    rows = [
        {
            "id": new_id(),
            "club_id": club_id,
            "item_id": item_id,
            "name": name,
            "position": n,
            "stock": 0,
            "created_at": now,
            "updated_at": now,
        }
        for item_id, club_id, sizes in bind.execute(
            sa.select(ITEM.c.id, ITEM.c.club_id, ITEM.c.sizes)
        )
        for n, name in enumerate(names(sizes))
    ]
    if rows:
        op.bulk_insert(SIZE, rows)

    op.add_column(
        "shop_item",
        sa.Column("count_stock", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("shop_item", sa.Column("expected_on", sa.Date(), nullable=True))
    op.drop_column("shop_item", "sizes")

    with op.batch_alter_table("shop_order") as batch:
        batch.add_column(sa.Column("size_id", sa.String(length=26), nullable=True))
        batch.add_column(sa.Column("stock_taken", sa.Integer(), nullable=False, server_default="0"))
        batch.create_foreign_key(
            op.f("fk_shop_order_size_id_shop_size"),
            "shop_size",
            ["size_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch.create_index(op.f("ix_shop_order_size_id"), ["size_id"], unique=False)
    # The orders of before find their size now: later it may get another name.
    of_order = (
        sa.select(SIZE.c.id)
        .where(
            SIZE.c.item_id == ORDER.c.item_id,
            SIZE.c.name == sa.func.trim(sa.func.coalesce(ORDER.c.size, "")),
        )
        .scalar_subquery()
    )
    op.execute(sa.update(ORDER).values(size_id=of_order))

    op.create_table(
        "shop_stock_move",
        sa.Column("item_id", sa.String(length=26), nullable=False),
        sa.Column("size_id", sa.String(length=26), nullable=False),
        sa.Column("size_name", sa.String(length=200), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("delta", sa.Integer(), nullable=False),
        sa.Column("after", sa.Integer(), nullable=False),
        sa.Column("note", sa.String(length=200), nullable=True),
        sa.Column("order_id", sa.String(length=26), nullable=True),
        *_business(),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_shop_stock_move_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["shop_item.id"],
            name=op.f("fk_shop_stock_move_item_id_shop_item"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["size_id"],
            ["shop_size.id"],
            name=op.f("fk_shop_stock_move_size_id_shop_size"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["shop_order.id"],
            name=op.f("fk_shop_stock_move_order_id_shop_order"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_shop_stock_move")),
    )
    op.create_index(
        op.f("ix_shop_stock_move_club_id"), "shop_stock_move", ["club_id"], unique=False
    )
    op.create_index(
        op.f("ix_shop_stock_move_size_id"), "shop_stock_move", ["size_id"], unique=False
    )
    op.create_index(
        op.f("ix_shop_stock_move_order_id"), "shop_stock_move", ["order_id"], unique=False
    )
    op.create_index(
        "ix_shop_stock_move_item_created",
        "shop_stock_move",
        ["item_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    """The names go back into one line; the numbers, the days and the table of sizes have
    no place in the older version."""
    op.drop_table("shop_stock_move")
    with op.batch_alter_table("shop_order") as batch:
        batch.drop_index(op.f("ix_shop_order_size_id"))
        batch.drop_constraint(op.f("fk_shop_order_size_id_shop_size"), type_="foreignkey")
        batch.drop_column("stock_taken")
        batch.drop_column("size_id")
    op.add_column("shop_item", sa.Column("sizes", sa.String(length=SIZES_MAX), nullable=True))
    bind = op.get_bind()
    lines: dict[str, list[str]] = {}
    for item_id, name in bind.execute(
        sa.select(SIZE.c.item_id, SIZE.c.name)
        .where(SIZE.c.deleted_at.is_(None), SIZE.c.name != "")
        .order_by(SIZE.c.item_id, SIZE.c.position, SIZE.c.id)
    ):
        lines.setdefault(item_id, []).append(name)
    for item_id, found in lines.items():
        line = ", ".join(found)
        while len(line) > SIZES_MAX:  # cannot come from the form; never half a name
            found.pop()
            line = ", ".join(found)
        bind.execute(ITEM.update().where(ITEM.c.id == item_id).values(sizes=line))
    op.drop_column("shop_item", "expected_on")
    op.drop_column("shop_item", "count_stock")
    op.drop_table("shop_size")
