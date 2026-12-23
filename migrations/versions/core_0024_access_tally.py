"""how many personal cards an account opened and took out, by the hour

``access_tally`` holds numbers only (club, account, hour, how many), for two weeks: enough
to tell the super-administrator about an unusual amount. Nothing is filled in here.

Revision ID: core_0024
Revises: core_0022
Create Date: 2026-12-23 21:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "core_0024"
down_revision: str | Sequence[str] | None = "core_0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "access_tally",
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("club_id", sa.String(length=26), nullable=False),
        sa.Column("user_id", sa.String(length=26), nullable=False),
        sa.Column("hour", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cards", sa.Integer(), nullable=False),
        sa.Column("records", sa.Integer(), nullable=False),
        sa.Column("told_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["club_id"], ["club.id"], name=op.f("fk_access_tally_club_id_club"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["user.id"], name=op.f("fk_access_tally_user_id_user"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_access_tally")),
        sa.UniqueConstraint("club_id", "user_id", "hour", name=op.f("uq_access_tally_club_id")),
    )
    op.create_index(op.f("ix_access_tally_hour"), "access_tally", ["hour"])
    op.create_index(op.f("ix_access_tally_user_id"), "access_tally", ["user_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_access_tally_user_id"), table_name="access_tally")
    op.drop_index(op.f("ix_access_tally_hour"), table_name="access_tally")
    op.drop_table("access_tally")
