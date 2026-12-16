"""membership: freeze periods instead of the "frozen" flag

A freeze becomes a period with a first and a last day (``membership_freeze``); the end
date of a membership is computed from its periods and the flag column goes away.

The flag had no dates, so nothing is extended for the past: a membership that has the
flag set gets one open period that starts on the day of the upgrade (the club's day, by
its time zone), or on the membership's first day when that is still to come. A flagged
membership whose term is already over gets no period: its start would lie outside the
term, and from now on it is simply expired.

Also ``membership.expiring_told``: the last day the daily ``MembershipExpiring`` event
was published for, so that a freeze that moves the last day does not repeat the event.

Revision ID: membership_0003
Revises: membership_0002
Create Date: 2026-12-15 21:00:00
"""

import json
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime

import sqlalchemy as sa
from alembic import op

from app.core import timezones
from app.core.ids import new_id

revision: str = "membership_0003"
down_revision: str | Sequence[str] | None = "membership_0002"
branch_labels: str | Sequence[str] | None = None
# The day of the upgrade is the club's: its time zone is a club option (core_0010).
depends_on: str | Sequence[str] | None = "core_0010"

# Tests name the day of the upgrade through this attribute of the Alembic config
# (``cfg.attributes[UPGRADE_DAY] = date(...)``); without it every club is asked its today.
UPGRADE_DAY = "membership.upgrade_day"

MEMBERSHIP = sa.table(
    "membership",
    sa.column("id", sa.String),
    sa.column("club_id", sa.String),
    sa.column("start_date", sa.Date),
    sa.column("end_date", sa.Date),
    sa.column("frozen", sa.Boolean),
)
FREEZE = sa.table(
    "membership_freeze",
    sa.column("id", sa.String),
    sa.column("club_id", sa.String),
    sa.column("membership_id", sa.String),
    sa.column("start_date", sa.Date),
    sa.column("end_date", sa.Date),
    sa.column("created_at", sa.DateTime(timezone=True)),
    sa.column("updated_at", sa.DateTime(timezone=True)),
    sa.column("deleted_at", sa.DateTime(timezone=True)),
)
CLUB_OPTION = sa.table(
    "club_option", sa.column("club_id", sa.String), sa.column("key", sa.String), sa.column("value")
)


def club_days(bind: sa.Connection, now: datetime) -> Callable[[str], date]:
    """Which day it is in each club at the moment ``now``: by the time zone the club
    chose (the option ``core.timezone``), else by the installation's."""
    zones: dict[str, str] = {}
    rows = bind.execute(
        sa.select(CLUB_OPTION.c.club_id, CLUB_OPTION.c.value).where(
            CLUB_OPTION.c.key == "core.timezone"
        )
    )
    for club_id, value in rows:
        # A JSON column: SQLite hands the text ('"Europe/Kyiv"'), PostgreSQL the value.
        if isinstance(value, str) and value.startswith('"'):
            value = json.loads(value)
        zones[club_id] = str(value)

    def day(club_id: str) -> date:
        zone = timezones.zone(zones.get(club_id, "")) or timezones.installation_zone()
        return now.astimezone(zone).date()

    return day


def flags_to_periods(bind: sa.Connection, day_of: Callable[[str], date]) -> int:
    """Give every flagged membership whose term is not over an open freeze period from
    the club's day ``day_of(club_id)``. Deleted memberships too: they may be restored.
    Returns how many periods were made."""
    now = datetime.now(UTC)
    rows = []
    flagged = bind.execute(
        sa.select(
            MEMBERSHIP.c.id, MEMBERSHIP.c.club_id, MEMBERSHIP.c.start_date, MEMBERSHIP.c.end_date
        ).where(MEMBERSHIP.c.frozen.is_(True))
    )
    for membership_id, club_id, start, end in flagged:
        day = max(day_of(club_id), start)
        if day <= end:
            rows.append(
                {
                    "id": new_id(),
                    "club_id": club_id,
                    "membership_id": membership_id,
                    "start_date": day,
                    "created_at": now,
                    "updated_at": now,
                }
            )
    if rows:
        bind.execute(FREEZE.insert(), rows)
    return len(rows)


def upgrade() -> None:
    op.create_table(
        "membership_freeze",
        sa.Column("membership_id", sa.String(length=26), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("reason", sa.String(length=300), nullable=True),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=26), nullable=True),
        sa.Column("updated_by", sa.String(length=26), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_by", sa.String(length=26), nullable=True),
        sa.Column("club_id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["club_id"],
            ["club.id"],
            name=op.f("fk_membership_freeze_club_id_club"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["membership_id"],
            ["membership.id"],
            name=op.f("fk_membership_freeze_membership_id_membership"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_membership_freeze")),
    )
    op.create_index(
        op.f("ix_membership_freeze_club_id"), "membership_freeze", ["club_id"], unique=False
    )
    op.create_index(
        "ix_membership_freeze_membership",
        "membership_freeze",
        ["membership_id", "start_date"],
        unique=False,
    )
    bind = op.get_bind()
    config = op.get_context().config
    fixed = config.attributes.get(UPGRADE_DAY) if config is not None else None
    day_of = (lambda _club: fixed) if fixed is not None else club_days(bind, datetime.now(UTC))
    flags_to_periods(bind, day_of)
    op.drop_column("membership", "frozen")
    # The last day the daily "expiring" event was published for (membership.jobs).
    op.add_column("membership", sa.Column("expiring_told", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("membership", "expiring_told")
    op.add_column(
        "membership",
        sa.Column("frozen", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    # What an open period meant before: the flag. Periods with dates have no place there.
    opened = sa.select(FREEZE.c.membership_id).where(
        FREEZE.c.deleted_at.is_(None), FREEZE.c.end_date.is_(None)
    )
    op.get_bind().execute(
        MEMBERSHIP.update().where(MEMBERSHIP.c.id.in_(opened)).values(frozen=sa.true())
    )
    op.drop_index("ix_membership_freeze_membership", table_name="membership_freeze")
    op.drop_index(op.f("ix_membership_freeze_club_id"), table_name="membership_freeze")
    op.drop_table("membership_freeze")
