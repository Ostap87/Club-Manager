"""family initial: the codes one athlete shows to another, and the relations

Revision ID: family_0001
Revises:
Create Date: 2026-12-24 13:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "family_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("family",)
depends_on: str | Sequence[str] | None = ("athletes_0001", "portal_0001")

LIVE = "status IN ('waiting', 'confirmed') AND deleted_at IS NULL"


def _business() -> list[sa.Column]:  # type: ignore[type-arg]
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


def _fk(table: str, column: str, target: str, ondelete: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column],
        [f"{target}.id"],
        name=op.f(f"fk_{table}_{column}_{target}"),
        ondelete=ondelete,
    )


def upgrade() -> None:
    op.create_table(
        "family_invite",
        sa.Column("athlete_id", sa.String(length=26), nullable=False),
        sa.Column("choice", sa.String(length=16), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=12), nullable=False),
        sa.Column("author_name", sa.String(length=200), nullable=False),
        *_business(),
        _fk("family_invite", "athlete_id", "athlete", "CASCADE"),
        _fk("family_invite", "club_id", "club", "RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_family_invite")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_family_invite_token_hash")),
    )
    op.create_index(op.f("ix_family_invite_athlete_id"), "family_invite", ["athlete_id"])
    op.create_index(op.f("ix_family_invite_club_id"), "family_invite", ["club_id"])
    op.create_table(
        "family_relation",
        sa.Column("athlete_id", sa.String(length=26), nullable=False),
        sa.Column("other_id", sa.String(length=26), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("pair", sa.String(length=53), nullable=False),
        sa.Column("status", sa.String(length=12), nullable=False),
        sa.Column("asked_name", sa.String(length=200), nullable=False),
        sa.Column("agreed_name", sa.String(length=200), nullable=False),
        sa.Column("decided_name", sa.String(length=200), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("age_checked", sa.Boolean(), nullable=False),
        sa.Column("child_alone", sa.Boolean(), nullable=False),
        sa.Column("access_allowed", sa.Boolean(), nullable=False),
        sa.Column("access_link_id", sa.String(length=26), nullable=True),
        *_business(),
        _fk("family_relation", "athlete_id", "athlete", "CASCADE"),
        _fk("family_relation", "other_id", "athlete", "CASCADE"),
        _fk("family_relation", "access_link_id", "portal_link", "SET NULL"),
        _fk("family_relation", "club_id", "club", "RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_family_relation")),
    )
    for column in ("athlete_id", "other_id", "status", "club_id"):
        op.create_index(op.f(f"ix_family_relation_{column}"), "family_relation", [column])
    op.create_index(
        "ux_family_relation_live",
        "family_relation",
        ["pair"],
        unique=True,
        sqlite_where=sa.text(LIVE),
        postgresql_where=sa.text(LIVE),
    )


def downgrade() -> None:
    op.drop_table("family_relation")
    op.drop_table("family_invite")
