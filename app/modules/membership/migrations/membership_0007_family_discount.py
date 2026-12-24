"""membership: the discount of one family

A percent given to the people of one family, and when. Empty for the groups joined by hand
before.

Downgrade: the discounts of families are lost, their groups go with them (without the
percent they would join people into a family); the memberships keep their price.

Revision ID: membership_0007
Revises: membership_0006
Create Date: 2026-12-24 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "membership_0007"
down_revision: str | Sequence[str] | None = "membership_0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GROUP = "membership_discount_group"
MEMBER = "membership_discount_member"


def upgrade() -> None:
    with op.batch_alter_table(GROUP) as batch:
        batch.add_column(sa.Column("percent", sa.Numeric(5, 2), nullable=True))
        batch.add_column(sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.execute(
        f"DELETE FROM {MEMBER} WHERE group_id IN "  # noqa: S608 - fixed names
        f"(SELECT id FROM {GROUP} WHERE percent IS NOT NULL)"
    )
    op.execute(f"DELETE FROM {GROUP} WHERE percent IS NOT NULL")  # noqa: S608 - fixed name
    with op.batch_alter_table(GROUP) as batch:
        batch.drop_column("decided_at")
        batch.drop_column("percent")
