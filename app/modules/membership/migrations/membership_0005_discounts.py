"""membership: family and group discounts

The rules, the families and groups joined by hand, and the discount kept in every
membership. Memberships that exist already have none: their base is their price and the
discount is 0, so no price, debt or report changes.

Downgrade: a membership keeps ``price``, the total its athlete owes; how it was worked
out, the rules and the joined people are lost.

Revision ID: membership_0005
Revises: membership_0004
Create Date: 2026-12-22 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "membership_0005"
down_revision: str | Sequence[str] | None = "membership_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Plain SQL that SQLite and PostgreSQL both run. Deleted memberships too: they may be
# restored from the trash.
BASE_IS_PRICE = "UPDATE membership SET base_price = price"


def _common() -> list[sa.Column]:  # type: ignore[type-arg]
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


def _club(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["club_id"], ["club.id"], name=op.f(f"fk_{table}_club_id_club"), ondelete="RESTRICT"
    )


def upgrade() -> None:
    op.create_table(
        "membership_discount_rule",
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("basis", sa.String(length=16), nullable=False),
        sa.Column("min_people", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("value", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("plan_ids", sa.JSON(), nullable=False),
        sa.Column("starts_on", sa.Date(), nullable=True),
        sa.Column("ends_on", sa.Date(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        *_common(),
        _club("membership_discount_rule"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_membership_discount_rule")),
    )
    op.create_index(
        op.f("ix_membership_discount_rule_club_id"), "membership_discount_rule", ["club_id"]
    )
    op.create_table(
        "membership_discount_group",
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("basis", sa.String(length=16), nullable=False),
        *_common(),
        _club("membership_discount_group"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_membership_discount_group")),
    )
    op.create_index(
        op.f("ix_membership_discount_group_club_id"), "membership_discount_group", ["club_id"]
    )
    op.create_table(
        "membership_discount_member",
        sa.Column("group_id", sa.String(length=26), nullable=False),
        sa.Column("athlete_id", sa.String(length=26), nullable=False),
        *_common(),
        _club("membership_discount_member"),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["membership_discount_group.id"],
            name=op.f("fk_membership_discount_member_group_id_membership_discount_group"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["athlete_id"],
            ["athlete.id"],
            name=op.f("fk_membership_discount_member_athlete_id_athlete"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_membership_discount_member")),
    )
    for column in ("club_id", "group_id", "athlete_id"):
        op.create_index(
            op.f(f"ix_membership_discount_member_{column}"), "membership_discount_member", [column]
        )
    money = sa.Numeric(precision=10, scale=2)
    op.add_column("membership", sa.Column("base_price", money, nullable=False, server_default="0"))
    op.add_column(
        "membership", sa.Column("discount_amount", money, nullable=False, server_default="0")
    )
    op.add_column("membership", sa.Column("discount_name", sa.String(length=120), nullable=True))
    op.add_column(
        "membership",
        sa.Column("discount_percent", sa.Numeric(precision=5, scale=2), nullable=True),
    )
    op.add_column("membership", sa.Column("discount_people", sa.Integer(), nullable=True))
    op.execute(BASE_IS_PRICE)


def downgrade() -> None:
    for column in (
        "discount_people",
        "discount_percent",
        "discount_name",
        "discount_amount",
        "base_price",
    ):
        op.drop_column("membership", column)
    op.drop_table("membership_discount_member")
    op.drop_table("membership_discount_group")
    op.drop_table("membership_discount_rule")
