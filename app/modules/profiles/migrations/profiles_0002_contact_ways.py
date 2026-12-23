"""user_profile: up to three ways to reach the person, and whether families see the number

``contact_ways`` takes the place of ``preferred_channel``: the channel somebody chose
becomes the first way. ``shown_to_families_at``: when a coach read what families will see
and agreed. It is empty for everybody after the update, so nobody's number is shown before
the coach has said so.

Downgrade: the first way the old version knows (it had no Viber and no WhatsApp) goes back
to ``preferred_channel``; the other ways and the agreement are lost.

Revision ID: profiles_0002
Revises: profiles_0001
Create Date: 2026-12-23 14:10:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "profiles_0002"
down_revision: str | Sequence[str] | None = "profiles_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy: what ``preferred_channel`` could say.
OLD_CHANNELS = ("phone", "telegram", "email", "in_app")
PROFILE = sa.table(
    "user_profile",
    sa.column("id", sa.String),
    sa.column("preferred_channel", sa.String),
    sa.column("contact_ways", sa.JSON(none_as_null=True)),
)
P = PROFILE.c


def ways_of(channel: str | None) -> list[str] | None:
    return [channel] if channel in OLD_CHANNELS else None


def channel_of(ways: object) -> str | None:
    if not isinstance(ways, list):
        return None
    return next((w for w in ways if w in OLD_CHANNELS), None)


def upgrade() -> None:
    with op.batch_alter_table("user_profile", schema=None) as batch_op:
        batch_op.add_column(sa.Column("contact_ways", sa.JSON(), nullable=True))
        batch_op.add_column(
            sa.Column("shown_to_families_at", sa.DateTime(timezone=True), nullable=True)
        )
    bind = op.get_bind()
    chosen = sa.select(P.id, P.preferred_channel).where(P.preferred_channel.is_not(None))
    for id_, channel in bind.execute(chosen).all():
        if (ways := ways_of(channel)) is not None:
            bind.execute(PROFILE.update().where(P.id == id_).values(contact_ways=ways))
    with op.batch_alter_table("user_profile", schema=None) as batch_op:
        batch_op.drop_column("preferred_channel")


def downgrade() -> None:
    with op.batch_alter_table("user_profile", schema=None) as batch_op:
        batch_op.add_column(sa.Column("preferred_channel", sa.String(length=16), nullable=True))
    bind = op.get_bind()
    for id_, ways in bind.execute(sa.select(P.id, P.contact_ways)).all():
        if (channel := channel_of(ways)) is not None:
            bind.execute(PROFILE.update().where(P.id == id_).values(preferred_channel=channel))
    with op.batch_alter_table("user_profile", schema=None) as batch_op:
        batch_op.drop_column("shown_to_families_at")
        batch_op.drop_column("contact_ways")
