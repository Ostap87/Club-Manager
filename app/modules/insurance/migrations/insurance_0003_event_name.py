"""insurance: the tournament a policy was bought for, after the tournament is gone for good

Revision ID: insurance_0003
Revises: insurance_0002
Create Date: 2026-12-25 12:00:00

The downgrade drops the column: a policy whose tournament was deleted for good is a general
one again, as it was before.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "insurance_0003"
down_revision: str | Sequence[str] | None = "insurance_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("insurance_policy", schema=None) as batch_op:
        batch_op.add_column(sa.Column("event_name", sa.String(length=255), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("insurance_policy", schema=None) as batch_op:
        batch_op.drop_column("event_name")
