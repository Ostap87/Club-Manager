"""insurance: photos of new policies sent from the personal cabinet

Revision ID: insurance_0002
Revises: insurance_0001
Create Date: 2026-12-23 16:00:00

The downgrade drops the table: the photos still waiting for a check are lost with it (a
confirmed one is a policy already and stays).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "insurance_0002"
down_revision: str | Sequence[str] | None = "insurance_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "insurance_policy_upload"
PENDING = "status = 'pending' AND deleted_at IS NULL"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("athlete_id", sa.String(length=26), nullable=False),
        sa.Column("file_key", sa.String(length=200), nullable=True),
        sa.Column("status", sa.String(length=12), nullable=False),
        sa.Column("author_name", sa.String(length=200), nullable=False),
        sa.Column("valid_until", sa.Date(), nullable=True),
        sa.Column("policy_id", sa.String(length=26), nullable=True),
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
            name=op.f("fk_insurance_policy_upload_athlete_id_athlete"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["policy_id"],
            ["insurance_policy.id"],
            name=op.f("fk_insurance_policy_upload_policy_id_insurance_policy"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_insurance_policy_upload_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_insurance_policy_upload")),
    )
    op.create_index(op.f("ix_insurance_policy_upload_athlete_id"), TABLE, ["athlete_id"])
    op.create_index(op.f("ix_insurance_policy_upload_club_id"), TABLE, ["club_id"])
    op.create_index(
        "ux_insurance_policy_upload_pending",
        TABLE,
        ["athlete_id"],
        unique=True,
        sqlite_where=sa.text(PENDING),
        postgresql_where=sa.text(PENDING),
    )


def downgrade() -> None:
    op.drop_index("ux_insurance_policy_upload_pending", table_name=TABLE)
    op.drop_index(op.f("ix_insurance_policy_upload_club_id"), table_name=TABLE)
    op.drop_index(op.f("ix_insurance_policy_upload_athlete_id"), table_name=TABLE)
    op.drop_table(TABLE)
