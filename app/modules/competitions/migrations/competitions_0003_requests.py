"""competitions: requests to take part from the personal cabinet

Revision ID: competitions_0003
Revises: competitions_0002
Create Date: 2026-12-23 16:10:00

The downgrade drops the table: the requests nobody has answered yet are lost with it (an
athlete who was put on the list is a registration already and stays).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "competitions_0003"
down_revision: str | Sequence[str] | None = "competitions_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "tournament_request"
PENDING = "status = 'pending' AND deleted_at IS NULL"
INDEXED = ("athlete_id", "tournament_id", "club_id")


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("athlete_id", sa.String(length=26), nullable=False),
        sa.Column("tournament_id", sa.String(length=26), nullable=False),
        sa.Column("note", sa.String(length=300), nullable=True),
        sa.Column("status", sa.String(length=12), nullable=False),
        sa.Column("author_name", sa.String(length=200), nullable=False),
        sa.Column("registration_id", sa.String(length=26), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_note", sa.String(length=300), nullable=True),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=26), nullable=True),
        sa.Column("updated_by", sa.String(length=26), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.String(length=26), nullable=True),
        sa.Column("club_id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["athlete_id"],
            ["athlete.id"],
            name=op.f("fk_tournament_request_athlete_id_athlete"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tournament_id"],
            ["tournament.id"],
            name=op.f("fk_tournament_request_tournament_id_tournament"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["registration_id"],
            ["tournament_registration.id"],
            name=op.f("fk_tournament_request_registration_id_tournament_registration"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_tournament_request_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tournament_request")),
    )
    for column in INDEXED:
        op.create_index(op.f(f"ix_{TABLE}_{column}"), TABLE, [column])
    op.create_index(
        "ux_tournament_request_pending",
        TABLE,
        ["athlete_id", "tournament_id"],
        unique=True,
        sqlite_where=sa.text(PENDING),
        postgresql_where=sa.text(PENDING),
    )


def downgrade() -> None:
    op.drop_index("ux_tournament_request_pending", table_name=TABLE)
    for column in reversed(INDEXED):
        op.drop_index(op.f(f"ix_{TABLE}_{column}"), table_name=TABLE)
    op.drop_table(TABLE)
