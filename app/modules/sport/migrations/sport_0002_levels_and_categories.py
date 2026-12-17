"""sport: federation rank scales, discipline and category of a membership

Revision ID: sport_0002
Revises: sport_0001
Create Date: 2026-12-17 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "sport_0002"
down_revision: str | Sequence[str] | None = "sport_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Built-in federations and the rank scales they award (matched by the seed code).
SCALES = {
    "bjj,bjj_kids": ("ibjjf", "ajp", "sjjif", "jjif", "ufbjj", "ubjjf", "ua_jj_league"),
    "sport": ("uww", "vfgu", "ua_mma", "ua_pankration"),
}


def upgrade() -> None:
    op.add_column("federation", sa.Column("rank_scales", sa.String(length=200), nullable=True))
    with op.batch_alter_table("federation_membership", schema=None) as batch_op:
        batch_op.add_column(sa.Column("discipline_id", sa.String(length=26), nullable=True))
        batch_op.add_column(sa.Column("weight_category_id", sa.String(length=26), nullable=True))
        batch_op.create_index(
            batch_op.f("ix_federation_membership_discipline_id"), ["discipline_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_federation_membership_weight_category_id"),
            ["weight_category_id"],
            unique=False,
        )
        batch_op.create_foreign_key(
            batch_op.f("fk_federation_membership_discipline_id_discipline"),
            "discipline",
            ["discipline_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            batch_op.f("fk_federation_membership_weight_category_id_weight_category"),
            "weight_category",
            ["weight_category_id"],
            ["id"],
            ondelete="SET NULL",
        )

    federation = sa.table(
        "federation", sa.column("code", sa.String), sa.column("rank_scales", sa.String)
    )
    for scales, codes in SCALES.items():
        op.execute(
            federation.update()
            .where(federation.c.code.in_(codes))
            .where(sa.or_(federation.c.rank_scales.is_(None), federation.c.rank_scales == ""))
            .values(rank_scales=scales)
        )


def downgrade() -> None:
    with op.batch_alter_table("federation_membership", schema=None) as batch_op:
        batch_op.drop_constraint(
            batch_op.f("fk_federation_membership_weight_category_id_weight_category"),
            type_="foreignkey",
        )
        batch_op.drop_constraint(
            batch_op.f("fk_federation_membership_discipline_id_discipline"), type_="foreignkey"
        )
        batch_op.drop_index(batch_op.f("ix_federation_membership_weight_category_id"))
        batch_op.drop_index(batch_op.f("ix_federation_membership_discipline_id"))
        batch_op.drop_column("weight_category_id")
        batch_op.drop_column("discipline_id")
    with op.batch_alter_table("federation", schema=None) as batch_op:
        batch_op.drop_column("rank_scales")
