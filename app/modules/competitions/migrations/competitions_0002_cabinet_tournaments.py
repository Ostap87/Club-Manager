"""competitions: whose tournament it is, and whether the cabinets show it

Revision ID: competitions_0002
Revises: competitions_0001
Create Date: 2026-12-23 13:00:00

The tournaments entered before get no member club and stay out of the cabinets: nobody
entered them for the families to see. The staff show them one by one.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "competitions_0002"
down_revision: str | Sequence[str] | None = "competitions_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("tournament", schema=None) as batch_op:
        batch_op.add_column(sa.Column("member_club_id", sa.String(length=26), nullable=True))
        batch_op.add_column(
            sa.Column("hidden", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.create_foreign_key(
            batch_op.f("fk_tournament_member_club_id_member_club"),
            "member_club",
            ["member_club_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index(batch_op.f("ix_tournament_member_club_id"), ["member_club_id"])
    tournament = sa.table("tournament", sa.column("hidden", sa.Boolean()))
    op.execute(tournament.update().values(hidden=sa.true()))


def downgrade() -> None:
    with op.batch_alter_table("tournament", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_tournament_member_club_id"))
        batch_op.drop_constraint(
            batch_op.f("fk_tournament_member_club_id_member_club"), type_="foreignkey"
        )
        batch_op.drop_column("hidden")
        batch_op.drop_column("member_club_id")
