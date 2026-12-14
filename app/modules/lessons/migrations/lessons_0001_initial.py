"""lessons initial: video lessons as links, their sections and the "watched" marks

Revision ID: lessons_0001
Revises:
Create Date: 2026-12-14 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "lessons_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("lessons",)
depends_on: str | Sequence[str] | None = ("athletes_0001",)

BUSINESS = (
    ("id", sa.String(length=26), False),
    ("created_at", sa.DateTime(timezone=True), False),
    ("updated_at", sa.DateTime(timezone=True), False),
    ("created_by", sa.String(length=26), True),
    ("updated_by", sa.String(length=26), True),
    ("deleted_at", sa.DateTime(timezone=True), True),
    ("deleted_by", sa.String(length=26), True),
    ("club_id", sa.String(length=26), False),
)


def _business() -> list[sa.Column]:
    return [sa.Column(name, type_, nullable=nullable) for name, type_, nullable in BUSINESS]


def _club_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["club_id"], ["club.id"], name=op.f(f"fk_{table}_club_id_club"), ondelete="RESTRICT"
    )


def upgrade() -> None:
    op.create_table(
        "lesson_section",
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        *_business(),
        _club_fk("lesson_section"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lesson_section")),
    )
    op.create_index(op.f("ix_lesson_section_club_id"), "lesson_section", ["club_id"], unique=False)
    op.create_table(
        "lesson",
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("url", sa.String(length=300), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("ref", sa.String(length=160), nullable=False),
        sa.Column("section_id", sa.String(length=26), nullable=True),
        sa.Column("discipline_id", sa.String(length=26), nullable=True),
        sa.Column("level", sa.String(length=16), nullable=True),
        sa.Column("duration_min", sa.Integer(), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("audience", sa.String(length=16), nullable=False),
        sa.Column("audience_id", sa.String(length=26), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        *_business(),
        _club_fk("lesson"),
        sa.ForeignKeyConstraint(
            ["section_id"],
            ["lesson_section.id"],
            name=op.f("fk_lesson_section_id_lesson_section"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["discipline_id"],
            ["discipline.id"],
            name=op.f("fk_lesson_discipline_id_discipline"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lesson")),
    )
    op.create_index(op.f("ix_lesson_club_id"), "lesson", ["club_id"], unique=False)
    op.create_index(op.f("ix_lesson_section_id"), "lesson", ["section_id"], unique=False)
    op.create_index(
        "ix_lesson_club_audience", "lesson", ["club_id", "audience", "audience_id"], unique=False
    )
    op.create_table(
        "lesson_view",
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("club_id", sa.String(length=26), nullable=False),
        sa.Column("lesson_id", sa.String(length=26), nullable=False),
        sa.Column("user_id", sa.String(length=26), nullable=False),
        sa.Column("athlete_id", sa.String(length=26), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        _club_fk("lesson_view"),
        sa.ForeignKeyConstraint(
            ["lesson_id"],
            ["lesson.id"],
            name=op.f("fk_lesson_view_lesson_id_lesson"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["user.id"], name=op.f("fk_lesson_view_user_id_user"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["athlete_id"],
            ["athlete.id"],
            name=op.f("fk_lesson_view_athlete_id_athlete"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lesson_view")),
        sa.UniqueConstraint("lesson_id", "user_id", "athlete_id", name="uq_lesson_view"),
    )
    op.create_index(op.f("ix_lesson_view_club_id"), "lesson_view", ["club_id"], unique=False)
    op.create_index(op.f("ix_lesson_view_lesson_id"), "lesson_view", ["lesson_id"], unique=False)
    op.create_index(op.f("ix_lesson_view_athlete_id"), "lesson_view", ["athlete_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_lesson_view_athlete_id"), table_name="lesson_view")
    op.drop_index(op.f("ix_lesson_view_lesson_id"), table_name="lesson_view")
    op.drop_index(op.f("ix_lesson_view_club_id"), table_name="lesson_view")
    op.drop_table("lesson_view")
    op.drop_index("ix_lesson_club_audience", table_name="lesson")
    op.drop_index(op.f("ix_lesson_section_id"), table_name="lesson")
    op.drop_index(op.f("ix_lesson_club_id"), table_name="lesson")
    op.drop_table("lesson")
    op.drop_index(op.f("ix_lesson_section_club_id"), table_name="lesson_section")
    op.drop_table("lesson_section")
