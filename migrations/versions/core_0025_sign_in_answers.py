"""what «Це не я» by a letter leaves on a device, and whose browser a sign-in try came from

``known_device.refused_at``: «Це не я» was said about the device by the link of a letter;
the answers given afterwards read it, so what stands after all of them does not depend on
their order. ``login_attempt.device_id``: the trusted device whose cookie came with a try,
so a browser the account knows is judged by its own wrong tries. Both start empty.

Revision ID: core_0025
Revises: core_0024
Create Date: 2026-12-24 09:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "core_0025"
down_revision: str | Sequence[str] | None = "core_0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "known_device", sa.Column("refused_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("login_attempt", sa.Column("device_id", sa.String(length=26), nullable=True))


def downgrade() -> None:
    op.drop_column("login_attempt", "device_id")
    op.drop_column("known_device", "refused_at")
