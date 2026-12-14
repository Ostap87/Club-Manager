"""regalia: grading rules (months and trainings expected before a promotion)

Revision ID: regalia_0002
Revises: regalia_0001
Create Date: 2026-12-14 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "regalia_0002"
down_revision: str | Sequence[str] | None = "regalia_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "grading_rule",
        sa.Column("rank_id", sa.String(length=26), nullable=True),
        sa.Column("stripe_months", sa.Integer(), nullable=True),
        sa.Column("stripe_trainings", sa.Integer(), nullable=True),
        sa.Column("belt_months", sa.Integer(), nullable=True),
        sa.Column("belt_trainings", sa.Integer(), nullable=True),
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
            name=op.f("fk_grading_rule_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["rank_id"],
            ["sport_rank.id"],
            name=op.f("fk_grading_rule_rank_id_sport_rank"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_grading_rule")),
    )
    op.create_index(op.f("ix_grading_rule_club_id"), "grading_rule", ["club_id"], unique=False)
    op.create_index(op.f("ix_grading_rule_rank_id"), "grading_rule", ["rank_id"], unique=False)
    op.create_index(
        "ux_grading_rule_rank",
        "grading_rule",
        ["club_id", "rank_id"],
        unique=True,
        sqlite_where=sa.text("deleted_at IS NULL"),
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ux_grading_rule_common",
        "grading_rule",
        ["club_id"],
        unique=True,
        sqlite_where=sa.text("rank_id IS NULL AND deleted_at IS NULL"),
        postgresql_where=sa.text("rank_id IS NULL AND deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "ux_grading_rule_common",
        table_name="grading_rule",
        sqlite_where=sa.text("rank_id IS NULL AND deleted_at IS NULL"),
        postgresql_where=sa.text("rank_id IS NULL AND deleted_at IS NULL"),
    )
    op.drop_index(
        "ux_grading_rule_rank",
        table_name="grading_rule",
        sqlite_where=sa.text("deleted_at IS NULL"),
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index(op.f("ix_grading_rule_rank_id"), table_name="grading_rule")
    op.drop_index(op.f("ix_grading_rule_club_id"), table_name="grading_rule")
    op.drop_table("grading_rule")
