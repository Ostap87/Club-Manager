"""attendance: where the roster of a session came from (a training group)

Revision ID: attendance_0002
Revises: attendance_0001
Create Date: 2026-12-14 20:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "attendance_0002"
down_revision: str | Sequence[str] | None = "attendance_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("attendance_session", sa.Column("source", sa.String(length=64), nullable=True))


def downgrade() -> None:
    op.drop_column("attendance_session", "source")
