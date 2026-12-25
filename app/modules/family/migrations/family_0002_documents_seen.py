"""family: the administrator saw the documents of a parent or a guardian

Only that it was said, with who and when next to it (``decided_name``, ``decided_at``):
nothing of the documents themselves.

Revision ID: family_0002
Revises: family_0001
Create Date: 2026-12-25 01:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "family_0002"
down_revision: str | Sequence[str] | None = "family_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("family_relation") as batch:
        batch.add_column(
            sa.Column("documents_seen", sa.Boolean(), nullable=False, server_default=sa.false())
        )


def downgrade() -> None:
    with op.batch_alter_table("family_relation") as batch:
        batch.drop_column("documents_seen")
