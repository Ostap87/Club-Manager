"""athlete: the emergency (parent) contact can be marked as verified by a coach or admin

``emergency_verified_at`` / ``emergency_verified_by`` stay empty for every existing row:
no contact has been confirmed yet.

Revision ID: athletes_0008
Revises: athletes_0007
Create Date: 2026-12-18 10:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "athletes_0008"
down_revision: str | Sequence[str] | None = "athletes_0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("athlete", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("emergency_verified_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(sa.Column("emergency_verified_by", sa.String(26), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("athlete", schema=None) as batch_op:
        batch_op.drop_column("emergency_verified_by")
        batch_op.drop_column("emergency_verified_at")
