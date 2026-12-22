"""expenses initial: the club's expenses and their categories

Revision ID: expenses_0001
Revises:
Create Date: 2026-12-22 10:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "expenses_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("expenses",)
depends_on: str | Sequence[str] | None = ("core_0001",)


def _business_columns() -> list[sa.Column]:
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


def upgrade() -> None:
    op.create_table(
        "expense_category",
        sa.Column("code", sa.String(length=24), nullable=True),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        *_business_columns(),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_expense_category_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_expense_category")),
    )
    with op.batch_alter_table("expense_category", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_expense_category_club_id"), ["club_id"], unique=False)
        batch_op.create_index(
            "uq_expense_category_club_code",
            ["club_id", "code"],
            unique=True,
            sqlite_where=sa.text("code IS NOT NULL"),
            postgresql_where=sa.text("code IS NOT NULL"),
        )

    op.create_table(
        "expense",
        sa.Column("spent_on", sa.Date(), nullable=False),
        sa.Column("category_id", sa.String(length=26), nullable=False),
        sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("receipt_key", sa.String(length=255), nullable=True),
        *_business_columns(),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["expense_category.id"],
            name=op.f("fk_expense_category_id_expense_category"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"], ["club.id"], name=op.f("fk_expense_club_id_club"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_expense")),
    )
    with op.batch_alter_table("expense", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_expense_category_id"), ["category_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_expense_club_id"), ["club_id"], unique=False)
        batch_op.create_index("ix_expense_club_spent_on", ["club_id", "spent_on"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("expense", schema=None) as batch_op:
        batch_op.drop_index("ix_expense_club_spent_on")
        batch_op.drop_index(batch_op.f("ix_expense_club_id"))
        batch_op.drop_index(batch_op.f("ix_expense_category_id"))

    op.drop_table("expense")
    with op.batch_alter_table("expense_category", schema=None) as batch_op:
        batch_op.drop_index("uq_expense_category_club_code")
        batch_op.drop_index(batch_op.f("ix_expense_category_club_id"))

    op.drop_table("expense_category")
