"""attendance: personal QR codes, entrance devices, where a mark came from

Revision ID: attendance_0003
Revises: attendance_0002
Create Date: 2026-12-17 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "attendance_0003"
down_revision: str | Sequence[str] | None = "attendance_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _business_columns() -> list[sa.Column[object]]:
    return [
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=26), nullable=True),
        sa.Column("updated_by", sa.String(length=26), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.String(length=26), nullable=True),
        sa.Column("club_id", sa.String(length=26), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "attendance_device",
        sa.Column("member_club_id", sa.String(length=26), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        *_business_columns(),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_attendance_device_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["member_club_id"],
            ["member_club.id"],
            name=op.f("fk_attendance_device_member_club_id_member_club"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_attendance_device")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_attendance_device_token_hash")),
    )
    op.create_index(
        op.f("ix_attendance_device_club_id"), "attendance_device", ["club_id"], unique=False
    )
    op.create_table(
        "attendance_code",
        sa.Column("athlete_id", sa.String(length=26), nullable=False),
        sa.Column("token", sa.String(length=64), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        *_business_columns(),
        sa.ForeignKeyConstraint(
            ["athlete_id"],
            ["athlete.id"],
            name=op.f("fk_attendance_code_athlete_id_athlete"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_attendance_code_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_attendance_code")),
        sa.UniqueConstraint("athlete_id", name=op.f("uq_attendance_code_athlete_id")),
        sa.UniqueConstraint("token", name=op.f("uq_attendance_code_token")),
    )
    op.create_index(
        op.f("ix_attendance_code_club_id"), "attendance_code", ["club_id"], unique=False
    )
    op.add_column("attendance_mark", sa.Column("source", sa.String(length=16), nullable=True))


def downgrade() -> None:
    op.drop_column("attendance_mark", "source")
    op.drop_index(op.f("ix_attendance_code_club_id"), table_name="attendance_code")
    op.drop_table("attendance_code")
    op.drop_index(op.f("ix_attendance_device_club_id"), table_name="attendance_device")
    op.drop_table("attendance_device")
