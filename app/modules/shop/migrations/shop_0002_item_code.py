"""shop: the club's own code of an item and its photo's checksum, for the catalogue import

Revision ID: shop_0002
Revises: shop_0001
Create Date: 2026-12-14 15:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "shop_0002"
down_revision: str | Sequence[str] | None = "shop_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LIVE = "deleted_at IS NULL AND code IS NOT NULL"


def upgrade() -> None:
    op.add_column("shop_item", sa.Column("code", sa.String(length=40), nullable=True))
    op.add_column("shop_item", sa.Column("photo_sha256", sa.String(length=64), nullable=True))
    op.create_index(
        "uq_shop_item_club_code",
        "shop_item",
        ["club_id", "code"],
        unique=True,
        sqlite_where=sa.text(LIVE),
        postgresql_where=sa.text(LIVE),
    )


def downgrade() -> None:
    op.drop_index("uq_shop_item_club_code", table_name="shop_item")
    with op.batch_alter_table("shop_item") as batch:
        batch.drop_column("photo_sha256")
        batch.drop_column("code")
