"""notifications: reminders for the personal cabinets

Revision ID: notifications_0003
Revises: notifications_0002
Create Date: 2026-12-15 10:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "notifications_0003"
down_revision: str | Sequence[str] | None = "notifications_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Plain ADD COLUMN: no table rebuild on SQLite.
    op.add_column(
        "reminder_rule",
        sa.Column("to_cabinets", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "notification_delivery", sa.Column("athlete_id", sa.String(length=26), nullable=True)
    )
    op.create_index(
        "ix_notification_delivery_user_created",
        "notification_delivery",
        ["recipient_user_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_notification_delivery_user_created", table_name="notification_delivery")
    op.drop_column("notification_delivery", "athlete_id")
    op.drop_column("reminder_rule", "to_cabinets")
