"""notifications: the first day a rule about debts reminds of

Revision ID: notifications_0008
Revises: notifications_0007
Create Date: 2026-12-25 15:00:00

The rules that exist get no such day: one that is on goes on as before the upgrade, one
that is off gets its day when it is switched on.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "notifications_0008"
down_revision: str | Sequence[str] | None = "notifications_0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("reminder_rule", sa.Column("effective_from", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("reminder_rule", "effective_from")
