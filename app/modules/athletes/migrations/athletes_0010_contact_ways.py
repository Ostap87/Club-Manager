"""athlete, athlete_parent: how the person likes to be reached

``contact_ways``: up to three keys (phone, viber, whatsapp, telegram, email, in_app) in the
person's order; NULL: nothing said. No data step: nobody was asked before.

Downgrade: the columns go, the contacts themselves stay.

Revision ID: athletes_0010
Revises: athletes_0009
Create Date: 2026-12-23 14:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "athletes_0010"
down_revision: str | Sequence[str] | None = "athletes_0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("athlete", "athlete_parent")


def upgrade() -> None:
    for table in TABLES:
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.add_column(sa.Column("contact_ways", sa.JSON(), nullable=True))


def downgrade() -> None:
    for table in reversed(TABLES):
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.drop_column("contact_ways")
