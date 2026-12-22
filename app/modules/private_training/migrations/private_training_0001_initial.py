"""private_training initial: the private trainings and their athletes

Revision ID: private_training_0001
Revises:
Create Date: 2026-12-22 22:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "private_training_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("private_training",)
# private_training -> discipline, private_training_athlete -> athlete (athletes)
depends_on: str | Sequence[str] | None = ("athletes_0001",)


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
        "private_training",
        sa.Column("coach_user_id", sa.String(length=26), nullable=True),
        sa.Column("discipline_id", sa.String(length=26), nullable=True),
        sa.Column("held_on", sa.Date(), nullable=False),
        sa.Column("starts_at", sa.String(length=5), nullable=False),
        sa.Column("duration_min", sa.Integer(), nullable=False),
        sa.Column("place", sa.String(length=120), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        *_business_columns(),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_private_training_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["coach_user_id"],
            ["user.id"],
            name=op.f("fk_private_training_coach_user_id_user"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["discipline_id"],
            ["discipline.id"],
            name=op.f("fk_private_training_discipline_id_discipline"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_private_training")),
    )
    with op.batch_alter_table("private_training", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_private_training_club_id"), ["club_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_private_training_held_on"), ["held_on"], unique=False)
        batch_op.create_index(
            "ix_private_training_coach_day", ["coach_user_id", "held_on"], unique=False
        )

    op.create_table(
        "private_training_athlete",
        sa.Column("training_id", sa.String(length=26), nullable=False),
        sa.Column("athlete_id", sa.String(length=26), nullable=False),
        sa.Column("takes_part", sa.Boolean(), nullable=False),
        *_business_columns(),
        sa.ForeignKeyConstraint(
            ["athlete_id"],
            ["athlete.id"],
            name=op.f("fk_private_training_athlete_athlete_id_athlete"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_private_training_athlete_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["training_id"],
            ["private_training.id"],
            name=op.f("fk_private_training_athlete_training_id_private_training"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_private_training_athlete")),
        sa.UniqueConstraint(
            "training_id", "athlete_id", name=op.f("uq_private_training_athlete_training_id")
        ),
    )
    with op.batch_alter_table("private_training_athlete", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_private_training_athlete_athlete_id"), ["athlete_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_private_training_athlete_club_id"), ["club_id"], unique=False
        )


def downgrade() -> None:
    op.drop_table("private_training_athlete")
    op.drop_table("private_training")
