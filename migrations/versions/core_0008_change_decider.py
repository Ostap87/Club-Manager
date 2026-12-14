"""change requests: a permission that lets a coach decide a request

Revision ID: core_0008
Revises: core_0007
Create Date: 2026-12-14 20:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "core_0008"
down_revision: str | Sequence[str] | None = "core_0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "change_request", sa.Column("decide_permission", sa.String(length=96), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("change_request", "decide_permission")
