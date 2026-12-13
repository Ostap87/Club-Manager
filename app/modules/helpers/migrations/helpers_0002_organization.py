"""contacts of people outside the club: organization, position, place

Native ADD COLUMN only: the table is not rebuilt.

Revision ID: helpers_0002
Revises: helpers_0001
Create Date: 2026-12-13 15:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "helpers_0002"
down_revision: str | Sequence[str] | None = "helpers_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("helper", sa.Column("organization", sa.String(length=200), nullable=True))
    op.add_column("helper", sa.Column("position", sa.String(length=150), nullable=True))
    op.add_column("helper", sa.Column("place", sa.String(length=300), nullable=True))


def downgrade() -> None:
    op.drop_column("helper", "place")
    op.drop_column("helper", "position")
    op.drop_column("helper", "organization")
