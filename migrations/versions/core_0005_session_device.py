"""sessions remember the device: IP address and user agent

Native ADD COLUMN only: the table is not rebuilt. Sessions created before this revision
have no device information.

Revision ID: core_0005
Revises: core_0004
Create Date: 2026-12-14 01:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "core_0005"
down_revision: str | Sequence[str] | None = "core_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("user_session", sa.Column("ip", sa.String(length=64), nullable=True))
    op.add_column("user_session", sa.Column("user_agent", sa.String(length=300), nullable=True))


def downgrade() -> None:
    op.drop_column("user_session", "user_agent")
    op.drop_column("user_session", "ip")
