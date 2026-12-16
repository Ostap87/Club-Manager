"""exchange: what an import of a parked package already did

An import is committed row by row and may stop half way (the database is busy, the
process is killed). The parked package remembers which of its rows went through and
with what outcome, written in the row's own transaction, so that the same import can be
started again without importing a row twice; and the import record an attempt wrote, so
that the next attempt completes it instead of adding a second one.

Revision ID: exchange_0002
Revises: exchange_0001
Create Date: 2026-12-16 13:40:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "exchange_0002"
down_revision: str | Sequence[str] | None = "exchange_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Packages parked at the moment of the upgrade (they live one hour) did nothing yet.
    op.add_column(
        "exchange_upload",
        sa.Column("done", sa.JSON(), nullable=False, server_default="{}"),
    )
    op.add_column("exchange_upload", sa.Column("import_id", sa.String(length=26), nullable=True))


def downgrade() -> None:
    op.drop_column("exchange_upload", "import_id")
    op.drop_column("exchange_upload", "done")
