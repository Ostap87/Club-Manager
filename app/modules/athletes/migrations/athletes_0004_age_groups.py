"""per-club age groups (Administration -> Age groups)

Revision ID: athletes_0004
Revises: athletes_0003
Create Date: 2026-12-12 23:45:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "athletes_0004"
down_revision: str | Sequence[str] | None = "athletes_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Created empty: each club gets the built-in groups lazily (AgeGroupService).
    op.create_table(
        "age_group",
        sa.Column("code", sa.String(length=32), nullable=True),
        sa.Column("name", sa.String(length=60), nullable=True),
        sa.Column("min_age", sa.Integer(), nullable=False),
        sa.Column("max_age", sa.Integer(), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=26), nullable=True),
        sa.Column("updated_by", sa.String(length=26), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.String(length=26), nullable=True),
        sa.Column("club_id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["club_id"], ["club.id"], name=op.f("fk_age_group_club_id_club"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_age_group")),
    )
    with op.batch_alter_table("age_group", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_age_group_club_id"), ["club_id"], unique=False)
        batch_op.create_index("uq_age_group_club_code", ["club_id", "code"], unique=True)


def downgrade() -> None:
    with op.batch_alter_table("age_group", schema=None) as batch_op:
        batch_op.drop_index("uq_age_group_club_code")
        batch_op.drop_index(batch_op.f("ix_age_group_club_id"))
    op.drop_table("age_group")
