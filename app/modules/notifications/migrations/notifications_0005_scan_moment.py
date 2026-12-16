"""notifications: the real moment the reminder scan last looked at a rule

Revision ID: notifications_0005
Revises: notifications_0004
Create Date: 2026-12-16 21:00:00

``reminder_rule.scanned_at``: the day before today is caught up only when the rule was
looked at a moment ago (the club's calendar jumped), not after a pause of a day (the rule
or the module switched off, the server down). Empty for the rules that exist: they get
no catch-up until the scan has looked at them once.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "notifications_0005"
down_revision: str | Sequence[str] | None = "notifications_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Plain ADD COLUMN: no table rebuild on SQLite.
    op.add_column(
        "reminder_rule", sa.Column("scanned_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("reminder_rule", "scanned_at")
