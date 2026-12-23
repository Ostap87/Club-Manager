"""the day the daily job of the deleted records last ran, for each club

After a long break, a restored copy of the database or a wrong clock the job announces the
records again and waits a week. No row yet (every club after this migration) counts as a
break too, so the first run begins a week in which nothing is removed.

Revision ID: core_0022
Revises: core_0018
Create Date: 2026-12-23 21:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "core_0022"
down_revision: str | Sequence[str] | None = "core_0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "trash_retention_run",
        sa.Column("scope", sa.String(length=26), nullable=False),
        sa.Column("last_day", sa.Date(), nullable=False),
        sa.PrimaryKeyConstraint("scope", name=op.f("pk_trash_retention_run")),
    )


def downgrade() -> None:
    op.drop_table("trash_retention_run")
