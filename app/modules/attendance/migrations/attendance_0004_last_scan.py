"""attendance: when a personal code was last read and what came of it

Revision ID: attendance_0004
Revises: attendance_0003
Create Date: 2026-12-23 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "attendance_0004"
down_revision: str | Sequence[str] | None = "attendance_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("attendance_code") as batch:
        batch.add_column(sa.Column("last_scan_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("last_scan", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("attendance_code") as batch:
        batch.drop_column("last_scan")
        batch.drop_column("last_scan_at")
