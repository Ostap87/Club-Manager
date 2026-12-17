"""trials initial: trial sessions and the public links of the form

Revision ID: trials_0001
Revises:
Create Date: 2026-12-17 18:45:21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "trials_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = ("trials",)
# trial -> athlete, member_club (athletes) and training_group (groups)
depends_on: str | Sequence[str] | None = ("groups_0001",)


def upgrade() -> None:
    op.create_table(
        "trial_link",
        sa.Column("member_club_id", sa.String(length=26), nullable=True),
        sa.Column("token", sa.String(length=64), nullable=False),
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
            ["club_id"], ["club.id"], name=op.f("fk_trial_link_club_id_club"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["member_club_id"],
            ["member_club.id"],
            name=op.f("fk_trial_link_member_club_id_member_club"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trial_link")),
        sa.UniqueConstraint("token", name=op.f("uq_trial_link_token")),
    )
    with op.batch_alter_table("trial_link", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_trial_link_club_id"), ["club_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_trial_link_member_club_id"), ["member_club_id"], unique=False
        )

    op.create_table(
        "trial",
        sa.Column("athlete_id", sa.String(length=26), nullable=False),
        sa.Column("member_club_id", sa.String(length=26), nullable=True),
        sa.Column("group_id", sa.String(length=26), nullable=True),
        sa.Column("trial_date", sa.Date(), nullable=True),
        sa.Column("trial_time", sa.String(length=5), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("first_contact_on", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("price", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("possible_duplicate", sa.Boolean(), nullable=False),
        sa.Column("request_data", sa.JSON(), nullable=True),
        sa.Column("consent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("link_id", sa.String(length=26), nullable=True),
        sa.Column("ip_hash", sa.String(length=64), nullable=True),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=26), nullable=True),
        sa.Column("updated_by", sa.String(length=26), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.String(length=26), nullable=True),
        sa.Column("club_id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["athlete_id"],
            ["athlete.id"],
            name=op.f("fk_trial_athlete_id_athlete"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["club_id"], ["club.id"], name=op.f("fk_trial_club_id_club"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["training_group.id"],
            name=op.f("fk_trial_group_id_training_group"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["link_id"],
            ["trial_link.id"],
            name=op.f("fk_trial_link_id_trial_link"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["member_club_id"],
            ["member_club.id"],
            name=op.f("fk_trial_member_club_id_member_club"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trial")),
    )
    with op.batch_alter_table("trial", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_trial_athlete_id"), ["athlete_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_trial_club_id"), ["club_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_trial_ip_hash"), ["ip_hash"], unique=False)
        batch_op.create_index(batch_op.f("ix_trial_link_id"), ["link_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_trial_member_club_id"), ["member_club_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_trial_status"), ["status"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("trial", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_trial_status"))
        batch_op.drop_index(batch_op.f("ix_trial_member_club_id"))
        batch_op.drop_index(batch_op.f("ix_trial_link_id"))
        batch_op.drop_index(batch_op.f("ix_trial_ip_hash"))
        batch_op.drop_index(batch_op.f("ix_trial_club_id"))
        batch_op.drop_index(batch_op.f("ix_trial_athlete_id"))

    op.drop_table("trial")
    with op.batch_alter_table("trial_link", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_trial_link_member_club_id"))
        batch_op.drop_index(batch_op.f("ix_trial_link_club_id"))

    op.drop_table("trial_link")
