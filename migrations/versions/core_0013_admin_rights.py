"""administrators' rights and coaches with the administrator's powers (owner's decision Q8)

``user_club.admin_rights``: a coach-tier person the super-administrator gave the
administrator's powers in the club.

Administrators made from now on get narrow default rights in the admin area
(``app.core.rbac.admin_rights``). Existing administrators keep exactly what they had: each
gets, as their own level, "write" (or the widest level the right has) for every right
whose new default is narrower. The super-administrator narrows them by hand.

The downgrade removes the rights rows and the column; the administrators are back to
having every right, as before.

Revision ID: core_0013
Revises: core_0012
Create Date: 2026-12-18 12:00:00
"""

import os
import time
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "core_0013"
down_revision: str | Sequence[str] | None = "core_0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The rights and the widest level of each, when this migration was written; only those
# whose default is narrower than that level get a row (a frozen copy).
KEEP: dict[str, str] = {
    "admin.permissions": "write",
    "admin.interface": "write",
    "admin.modules": "write",
    "admin.options": "write",
    "admin.purge": "write",
}
# Every right: those above, and those whose default is already the widest level (no row).
ALL_RIGHTS = (*KEEP, "admin.users", "admin.trash", "admin.audit")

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
)
user = sa.table("user", sa.column("id", sa.String), sa.column("is_superadmin", sa.Boolean))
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


def upgrade() -> None:
    with op.batch_alter_table("user_club") as batch:
        batch.add_column(
            sa.Column("admin_rights", sa.Boolean(), nullable=False, server_default=sa.false())
        )
    with op.batch_alter_table("user_club") as batch:
        batch.alter_column("admin_rights", existing_type=sa.Boolean(), server_default=None)
    conn = op.get_bind()
    admins = conn.execute(
        sa.select(user_club.c.user_id, user_club.c.club_id)
        .join(user, user.c.id == user_club.c.user_id)
        .where(user_club.c.role == "admin", user.c.is_superadmin.is_not(True))
    ).all()
    for user_id, club_id in admins:
        have = set(
            conn.scalars(
                sa.select(grant.c.resource).where(
                    grant.c.club_id == club_id,
                    grant.c.user_id == user_id,
                    grant.c.resource.in_(ALL_RIGHTS),
                )
            )
        )
        for resource, level in KEEP.items():
            if resource in have:
                continue
            conn.execute(
                grant.insert().values(
                    id=_new_id(),
                    club_id=club_id,
                    user_id=user_id,
                    resource=resource,
                    level=level,
                    updated_at=sa.func.current_timestamp(),
                    updated_by=None,
                )
            )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(grant.delete().where(grant.c.resource.in_(ALL_RIGHTS)))
    with op.batch_alter_table("user_club") as batch:
        batch.drop_column("admin_rights")
