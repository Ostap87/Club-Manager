"""equipment initial: the club's things and who has them

Revision ID: equipment_0001
Revises:
Create Date: 2026-12-22 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "equipment_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("equipment",)
depends_on: str | Sequence[str] | None = ("athletes_0001",)

OPEN = "deleted_at IS NULL AND returned_on IS NULL"
NUMBERED = "deleted_at IS NULL AND inventory_number IS NOT NULL"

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
        "equipment_item",
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("size", sa.String(length=40), nullable=True),
        sa.Column("inventory_number", sa.String(length=40), nullable=True),
        sa.Column("condition", sa.String(length=16), nullable=False),
        *_business(),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_equipment_item_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_equipment_item")),
    )
    op.create_index(op.f("ix_equipment_item_club_id"), "equipment_item", ["club_id"], unique=False)
    op.create_index(
        "uq_equipment_item_club_number",
        "equipment_item",
        ["club_id", "inventory_number"],
        unique=True,
        sqlite_where=sa.text(NUMBERED),
        postgresql_where=sa.text(NUMBERED),
    )
    op.create_table(
        "equipment_issue",
        sa.Column("item_id", sa.String(length=26), nullable=False),
        sa.Column("athlete_id", sa.String(length=26), nullable=False),
        sa.Column("issued_on", sa.Date(), nullable=False),
        sa.Column("due_on", sa.Date(), nullable=False),
        sa.Column("deposit", sa.Numeric(precision=10, scale=2), nullable=True),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("returned_on", sa.Date(), nullable=True),
        sa.Column("returned_condition", sa.String(length=16), nullable=True),
        *_business(),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["equipment_item.id"],
            name=op.f("fk_equipment_issue_item_id_equipment_item"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["athlete_id"],
            ["athlete.id"],
            name=op.f("fk_equipment_issue_athlete_id_athlete"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_equipment_issue_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_equipment_issue")),
    )
    op.create_index(
        op.f("ix_equipment_issue_athlete_id"), "equipment_issue", ["athlete_id"], unique=False
    )
    op.create_index(
        op.f("ix_equipment_issue_club_id"), "equipment_issue", ["club_id"], unique=False
    )
    op.create_index(
        op.f("ix_equipment_issue_item_id"), "equipment_issue", ["item_id"], unique=False
    )
    op.create_index(
        "ix_equipment_issue_club_due", "equipment_issue", ["club_id", "due_on"], unique=False
    )
    # One thing is with one athlete at a time: the database's own word on it.
    op.create_index(
        "uq_equipment_issue_open",
        "equipment_issue",
        ["item_id"],
        unique=True,
        sqlite_where=sa.text(OPEN),
        postgresql_where=sa.text(OPEN),
    )


def downgrade() -> None:
    op.drop_table("equipment_issue")
    op.drop_table("equipment_item")
