"""interface visibility settings (Administration -> Interface)

Revision ID: core_0004
Revises: core_0003
Create Date: 2026-12-12 23:30:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "core_0004"
down_revision: str | Sequence[str] | None = "core_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ui_setting",
        sa.Column("club_id", sa.String(length=26), nullable=False),
        sa.Column("element", sa.String(length=120), nullable=False),
        sa.Column("user_id", sa.String(length=26), nullable=False),
        sa.Column("visible", sa.Boolean(), nullable=False),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_ui_setting_club_id_club"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ui_setting")),
        sa.UniqueConstraint("club_id", "element", "user_id", name=op.f("uq_ui_setting_club_id")),
    )


def downgrade() -> None:
    op.drop_table("ui_setting")
