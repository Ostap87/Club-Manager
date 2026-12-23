"""the role of the person at the reception, and who may scan the visitors

``user_club.club_role`` may be ``reception`` (tier ``coach``).

The right to scan the visitors at the entrance (``attendance.scan``) is new. The roles'
built-in defaults give it to head coaches, coaches and assistants, who mark attendance
anyway. This migration keeps to that where a club has decided otherwise: whoever may mark
attendance now ("write", or "propose", which writes the marks of today directly) may scan,
and whoever may not, may not:

* a role whose default for attendance the club lowered gets "none" for scanning;
* a person whose own level of attendance says something else than their role gets their
  own level for scanning too.

A level already stored for ``attendance.scan`` is left alone.

The downgrade leaves the people at the reception their account and their own levels only
(they become assistants without the role's defaults, never more than they had).

Revision ID: core_0016
Revises: core_0015
Create Date: 2026-12-23 18:00:00
"""

import os
import time
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "core_0016"
down_revision: str | Sequence[str] | None = "core_0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ATTENDANCE, SCAN = "attendance", "attendance.scan"
MARKING = ("write", "propose")

TIER_CHECK = (
    "(role = 'admin' AND club_role IN ('admin')) OR "
    "(role = 'coach' AND club_role IN ({coaches})) OR "
    "(role = 'athlete' AND club_role IN ('parent', 'athlete'))"
)
OLD_CHECK = TIER_CHECK.format(coaches="'head_coach', 'coach', 'assistant'")
NEW_CHECK = TIER_CHECK.format(coaches="'head_coach', 'coach', 'assistant', 'reception'")

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _new_id() -> str:
    """A ULID, like ``app.core.ids.new_id`` (migrations do not import the application)."""
    value = (int(time.time() * 1000) << 80) | int.from_bytes(os.urandom(10), "big")
    return "".join(_ALPHABET[(value >> (5 * i)) & 31] for i in reversed(range(26)))


user_club = sa.table(
    "user_club",
    sa.column("user_id", sa.String),
    sa.column("club_id", sa.String),
    sa.column("role", sa.String),
    sa.column("club_role", sa.String),
    sa.column("inherit_defaults", sa.Boolean),
)
grant = sa.table(
    "permission_grant",
    sa.column("id", sa.String),
    sa.column("club_id", sa.String),
    sa.column("user_id", sa.String),
    sa.column("resource", sa.String),
    sa.column("level", sa.String),
    sa.column("updated_at", sa.DateTime(timezone=True)),
    sa.column("updated_by", sa.String),
)
role_grant = sa.table(
    "role_grant",
    sa.column("id", sa.String),
    sa.column("club_id", sa.String),
    sa.column("role", sa.String),
    sa.column("resource", sa.String),
    sa.column("level", sa.String),
    sa.column("updated_at", sa.DateTime(timezone=True)),
    sa.column("updated_by", sa.String),
)
invitation = sa.table(
    "invitation",
    sa.column("club_role", sa.String),
    sa.column("preset", sa.String),
)


def _check(sql: str) -> None:
    with op.batch_alter_table("user_club") as batch:
        batch.drop_constraint("club_role_tier", type_="check")
        batch.create_check_constraint("club_role_tier", sql)


def _roles(conn: sa.Connection) -> set[tuple[str, str]]:
    """(club, role) of the roles that may not mark attendance; they may not scan either."""
    stored = {
        (r.club_id, r.role): r.resource
        for r in conn.execute(
            sa.select(role_grant.c.club_id, role_grant.c.role, role_grant.c.resource).where(
                role_grant.c.resource == SCAN
            )
        )
    }
    lowered = {
        (r.club_id, r.role)
        for r in conn.execute(
            sa.select(role_grant.c.club_id, role_grant.c.role).where(
                role_grant.c.resource == ATTENDANCE, role_grant.c.level.not_in(MARKING)
            )
        )
    }
    for club_id, role in sorted(lowered - set(stored)):
        conn.execute(
            role_grant.insert().values(
                id=_new_id(),
                club_id=club_id,
                role=role,
                resource=SCAN,
                level="none",
                updated_at=sa.func.current_timestamp(),
                updated_by=None,
            )
        )
    return lowered


def _people(conn: sa.Connection, lowered: set[tuple[str, str]]) -> None:
    own: dict[tuple[str, str], dict[str, str]] = {}
    for r in conn.execute(
        sa.select(grant.c.club_id, grant.c.user_id, grant.c.resource, grant.c.level).where(
            grant.c.resource.in_((ATTENDANCE, SCAN))
        )
    ):
        own.setdefault((r.club_id, r.user_id), {})[r.resource] = r.level
    people = conn.execute(
        sa.select(
            user_club.c.club_id,
            user_club.c.user_id,
            user_club.c.club_role,
            user_club.c.inherit_defaults,
        ).where(user_club.c.role == "coach")
    ).all()
    for club_id, user_id, role, inherit in people:
        levels = own.get((club_id, user_id), {})
        if SCAN in levels or ATTENDANCE not in levels:
            continue
        may = levels[ATTENDANCE] in MARKING
        by_role = bool(inherit) and (club_id, role) not in lowered
        if may != by_role:
            conn.execute(
                grant.insert().values(
                    id=_new_id(),
                    club_id=club_id,
                    user_id=user_id,
                    resource=SCAN,
                    level="write" if may else "none",
                    updated_at=sa.func.current_timestamp(),
                    updated_by=None,
                )
            )


def upgrade() -> None:
    _check(NEW_CHECK)
    conn = op.get_bind()
    _people(conn, _roles(conn))


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        user_club.update()
        .where(user_club.c.club_role == "reception")
        .values(club_role="assistant", inherit_defaults=False)
    )
    # A waiting invitation to the reception gives no rights of a wider role either.
    conn.execute(
        invitation.update()
        .where(invitation.c.club_role == "reception")
        .values(club_role="assistant", preset="none")
    )
    _check(OLD_CHECK)
