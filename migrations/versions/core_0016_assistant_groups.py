"""an assistant's right to see the groups stays the club's decision

Since 23.12.2026 the built-in default of the role "assistant" reads the training groups, so a new
assistant finds the schedule and today's trainings. A default is live: without this
migration every assistant who inherits it would see more after the update, unasked. So a
club that has assistants gets its own level for the role, "none", as they had until now
(a level the club has set stays), and «Потребує уваги» offers the administrator to give
the right (``app/modules/groups/attention.py``).

The downgrade removes those rows: the older default is "none" too.

Revision ID: core_0016
Revises: core_0015
Create Date: 2026-12-23 12:00:00
"""

import os
import time
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "core_0016"
down_revision: str | Sequence[str] | None = "core_0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLE, RESOURCE, LEVEL = "assistant", "training.group", "none"

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

user_club = sa.table(
    "user_club", sa.column("club_id", sa.String), sa.column("club_role", sa.String)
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


def _ulid() -> str:
    value = (int(time.time() * 1000) << 80) | int.from_bytes(os.urandom(10), "big")
    return "".join(_ALPHABET[(value >> shift) & 31] for shift in range(125, -1, -5))


def upgrade() -> None:
    conn = op.get_bind()
    has_row = sa.select(role_grant.c.club_id).where(
        role_grant.c.role == ROLE, role_grant.c.resource == RESOURCE
    )
    clubs = conn.scalars(
        sa.select(user_club.c.club_id)
        .where(user_club.c.club_role == ROLE, user_club.c.club_id.not_in(has_row))
        .distinct()
    ).all()
    for club_id in clubs:
        conn.execute(
            role_grant.insert().values(
                id=_ulid(),
                club_id=club_id,
                role=ROLE,
                resource=RESOURCE,
                level=LEVEL,
                updated_at=datetime.now(UTC),
                updated_by=None,
            )
        )


def downgrade() -> None:
    op.get_bind().execute(
        role_grant.delete().where(
            role_grant.c.role == ROLE,
            role_grant.c.resource == RESOURCE,
            role_grant.c.level == LEVEL,
            role_grant.c.updated_by.is_(None),
        )
    )
