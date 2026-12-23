"""membership: how to pay the club

The bank details the cabinet shows beside the debt: one set for the club and one for each
member club with an account of its own. Nothing is filled in at first.

Downgrade: the details are lost (the change log keeps what they were).

Revision ID: membership_0006
Revises: membership_0005
Create Date: 2026-12-23 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "membership_0006"
down_revision: str | Sequence[str] | None = "membership_0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "membership_payment_details"
COMMON = sa.text("member_club_id IS NULL AND deleted_at IS NULL")
OWN = sa.text("member_club_id IS NOT NULL AND deleted_at IS NULL")


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("member_club_id", sa.String(length=26), nullable=True),
        sa.Column("recipient", sa.String(length=200), nullable=True),
        sa.Column("iban", sa.String(length=29), nullable=True),
        sa.Column("tax_code", sa.String(length=10), nullable=True),
        sa.Column("bank", sa.String(length=120), nullable=True),
        sa.Column("purpose", sa.String(length=160), nullable=True),
        sa.Column("card_number", sa.String(length=19), nullable=True),
        sa.Column("pay_url", sa.String(length=500), nullable=True),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=26), nullable=True),
        sa.Column("updated_by", sa.String(length=26), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.String(length=26), nullable=True),
        sa.Column("club_id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["club_id"], ["club.id"], name=op.f(f"fk_{TABLE}_club_id_club"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["member_club_id"],
            ["member_club.id"],
            name=op.f(f"fk_{TABLE}_member_club_id_member_club"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{TABLE}")),
    )
    op.create_index(op.f(f"ix_{TABLE}_club_id"), TABLE, ["club_id"])
    op.create_index(
        "uq_membership_payment_details_common",
        TABLE,
        ["club_id"],
        unique=True,
        sqlite_where=COMMON,
        postgresql_where=COMMON,
    )
    op.create_index(
        "uq_membership_payment_details_member_club",
        TABLE,
        ["club_id", "member_club_id"],
        unique=True,
        sqlite_where=OWN,
        postgresql_where=OWN,
    )


def downgrade() -> None:
    op.drop_table(TABLE)
