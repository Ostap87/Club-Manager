"""notifications: the last day a waiting message still says something

Revision ID: notifications_0007
Revises: notifications_0006
Create Date: 2026-12-25 10:00:00

What waits in the queue at the moment of the upgrade has no such day and is sent as before.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "notifications_0007"
down_revision: str | Sequence[str] | None = "notifications_0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("notification_delivery", sa.Column("last_day", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("notification_delivery", "last_day")
