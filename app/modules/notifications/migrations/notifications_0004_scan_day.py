"""notifications: the last club day the reminder scan did for a rule

Revision ID: notifications_0004
Revises: notifications_0003
Create Date: 2026-12-16 15:30:00

``reminder_rule.scanned_on``: when the club's calendar jumps over a day before the
rule's send time (its time zone was moved east across midnight), the scan sees that the
day before today was never done and does it. Empty for the rules that exist: they start
counting with their next send time.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "notifications_0004"
down_revision: str | Sequence[str] | None = "notifications_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Plain ADD COLUMN: no table rebuild on SQLite.
    op.add_column("reminder_rule", sa.Column("scanned_on", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("reminder_rule", "scanned_on")
