"""membership: a plan may count private trainings

No plan does until an administrator switches it on, so no membership changes its count.

Revision ID: membership_0004
Revises: membership_0003
Create Date: 2026-12-22 21:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "membership_0004"
down_revision: str | Sequence[str] | None = "membership_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "membership_plan",
        sa.Column("counts_private", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("membership_plan", "counts_private")
