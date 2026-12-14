"""notifications: the club's outgoing mail entered on the settings page

Revision ID: notifications_0002
Revises: notifications_0001
Create Date: 2026-12-14 22:10:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "notifications_0002"
down_revision: str | Sequence[str] | None = "notifications_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "club_mail",
        sa.Column("preset", sa.String(length=16), nullable=False),
        sa.Column("host", sa.String(length=200), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("security", sa.String(length=16), nullable=False),
        sa.Column("address", sa.String(length=254), nullable=False),
        sa.Column("username", sa.String(length=254), nullable=True),
        sa.Column("password_sealed", sa.Text(), nullable=True),
        sa.Column("password_length", sa.Integer(), nullable=True),
        sa.Column("sender_name", sa.String(length=120), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=26), nullable=True),
        sa.Column("updated_by", sa.String(length=26), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.String(length=26), nullable=True),
        sa.Column("club_id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["club_id"], ["club.id"], name=op.f("fk_club_mail_club_id_club"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_club_mail")),
        sa.UniqueConstraint("club_id", name="uq_club_mail_club_id"),
    )
    op.create_index(op.f("ix_club_mail_club_id"), "club_mail", ["club_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_club_mail_club_id"), table_name="club_mail")
    op.drop_table("club_mail")
