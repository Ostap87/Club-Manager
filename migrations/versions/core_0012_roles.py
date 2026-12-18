"""separate roles: head coach, coach, assistant, parent, athlete (owner's decision Q2)

``user_club.club_role`` is the role people see; ``user_club.role`` stays its access tier.
``role_grant`` holds the club's changes to a role's default rights.

Existing people keep exactly the rights they had:

* a coach whose last preset is known (the audit log) gets that role and inherits its
  defaults; of their own levels only those that differ from the role's default stay. A
  resource the defaults below know and the person had no level for gets an explicit
  "none", so nothing widens;
* any other coach becomes "coach" without inheriting: as before, no level means none;
* a cabinet account whose live links are all "parent" becomes "parent", else "athlete";
* a waiting coach invitation without a preset gave no levels; it now says so ("none"),
  or accepting it would give the coach role's defaults.

The downgrade writes every inherited level back as the person's own level, so nobody
loses or gains access either way.

Revision ID: core_0012
Revises: core_0011
Create Date: 2026-12-17 12:00:00
"""

import os
import time
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "core_0012"
down_revision: str | Sequence[str] | None = "core_0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLES = ("head_coach", "coach", "assistant")
# The roles' built-in defaults when this migration was written (head coach, coach,
# assistant), as ``app.core.rbac.defaults`` computes them: a frozen copy, so the migration
# does not change when the code does.
DEFAULTS: dict[str, tuple[str, str, str]] = {
    "athlete.core": ("W", "P", "R"),
    "athlete.contacts": ("W", "R", "R"),
    "athlete.weight": ("W", "W", "W"),
    "athlete.notes": ("W", "W", "N"),
    "athlete.documents": ("W", "R", "N"),
    "athlete.identity": ("W", "N", "N"),
    "athlete.share": ("W", "N", "N"),
    "report": ("W", "R", "N"),
    "athlete.federation": ("W", "R", "N"),
    "athlete.regalia": ("W", "P", "R"),
    "tournament": ("W", "R", "R"),
    "athlete.results": ("W", "W", "R"),
    "athlete.insurance": ("W", "R", "N"),
    "attendance": ("W", "W", "W"),
    "membership": ("W", "R", "N"),
    "membership.payment": ("W", "N", "N"),
    "medical": ("W", "R", "N"),
    "profile": ("W", "R", "N"),
    "coach": ("W", "R", "R"),
    "notification": ("W", "R", "N"),
    "exchange": ("R", "N", "N"),
    "team": ("W", "W", "R"),
    "helper": ("W", "W", "N"),
    "mail": ("W", "N", "N"),
    "cloud": ("R", "N", "N"),
    "telegram": ("W", "R", "N"),
    "athlete.restriction": ("W", "W", "R"),
    "training.group": ("W", "R", "N"),
    "training.plan": ("W", "R", "N"),
    "shop.item": ("W", "R", "N"),
    "shop.order": ("W", "R", "N"),
    "athlete.account": ("W", "R", "N"),
    "message": ("W", "R", "N"),
    "lesson": ("W", "R", "N"),
    "summary": ("W", "R", "N"),
    "trial": ("W", "R", "N"),
}
_LEVEL = {"N": "none", "R": "read", "P": "propose", "W": "write"}
PRESET_ROLES = {"head": "head_coach", "coach": "coach", "assistant": "assistant"}

TIER_CHECK = (
    "(role = 'admin' AND club_role IN ('admin')) OR "
    "(role = 'coach' AND club_role IN ('head_coach', 'coach', 'assistant')) OR "
    "(role = 'athlete' AND club_role IN ('parent', 'athlete'))"
)

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _new_id() -> str:
    """A ULID, like ``app.core.ids.new_id`` (migrations do not import the application)."""
    value = (int(time.time() * 1000) << 80) | int.from_bytes(os.urandom(10), "big")
    return "".join(_ALPHABET[(value >> (5 * i)) & 31] for i in reversed(range(26)))


def default_level(role: str, resource: str) -> str | None:
    found = DEFAULTS.get(resource)
    return _LEVEL[found[ROLES.index(role)]] if found else None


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
    sa.column("club_id", sa.String),
    sa.column("role", sa.String),
    sa.column("resource", sa.String),
    sa.column("level", sa.String),
)
invitation = sa.table(
    "invitation",
    sa.column("role", sa.String),
    sa.column("club_role", sa.String),
    sa.column("preset", sa.String),
    sa.column("accepted_at", sa.DateTime(timezone=True)),
    sa.column("revoked_at", sa.DateTime(timezone=True)),
)
audit = sa.table(
    "audit_log",
    sa.column("club_id", sa.String),
    sa.column("action", sa.String),
    sa.column("entity_type", sa.String),
    sa.column("entity_id", sa.String),
    sa.column("summary", sa.String),
    sa.column("created_at", sa.DateTime(timezone=True)),
    sa.column("id", sa.String),
)


def _own_levels(conn: sa.Connection, club_id: str, user_id: str) -> dict[str, str]:
    rows = conn.execute(
        sa.select(grant.c.resource, grant.c.level).where(
            grant.c.club_id == club_id, grant.c.user_id == user_id
        )
    )
    return {r.resource: r.level for r in rows}


def _last_preset(conn: sa.Connection, club_id: str, user_id: str) -> str | None:
    return conn.scalar(
        sa.select(audit.c.summary)
        .where(
            audit.c.club_id == club_id,
            audit.c.action == "permission_preset",
            audit.c.entity_type == "user",
            audit.c.entity_id == user_id,
        )
        .order_by(audit.c.created_at.desc(), audit.c.id.desc())
        .limit(1)
    )


def _add_grant(conn: sa.Connection, club_id: str, user_id: str, resource: str, level: str) -> None:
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


def _migrate_coaches(conn: sa.Connection) -> None:
    coaches = conn.execute(
        sa.select(user_club.c.user_id, user_club.c.club_id).where(user_club.c.role == "coach")
    ).all()
    for user_id, club_id in coaches:
        role = PRESET_ROLES.get(_last_preset(conn, club_id, user_id) or "")
        where = (user_club.c.user_id == user_id) & (user_club.c.club_id == club_id)
        if role is None:
            conn.execute(user_club.update().where(where).values(club_role="coach"))
            continue
        own = _own_levels(conn, club_id, user_id)
        for resource in DEFAULTS:
            default = default_level(role, resource)
            level = own.get(resource, "none")
            if level == default:
                if resource in own:
                    conn.execute(
                        grant.delete().where(
                            grant.c.club_id == club_id,
                            grant.c.user_id == user_id,
                            grant.c.resource == resource,
                        )
                    )
            elif resource not in own:
                _add_grant(conn, club_id, user_id, resource, "none")
        conn.execute(user_club.update().where(where).values(club_role=role, inherit_defaults=True))


def _migrate_cabinets(conn: sa.Connection) -> None:
    conn.execute(
        user_club.update().where(user_club.c.role == "athlete").values(club_role="athlete")
    )
    if not sa.inspect(conn).has_table("portal_link"):
        return
    rows = conn.execute(
        sa.text(
            "SELECT club_id, user_id, relation FROM portal_link "
            "WHERE ended_at IS NULL AND deleted_at IS NULL"
        )
    ).all()
    kinds: dict[tuple[str, str], set[str]] = {}
    for club_id, user_id, relation in rows:
        kinds.setdefault((club_id, user_id), set()).add(relation)
    for (club_id, user_id), found in kinds.items():
        if found == {"parent"}:
            conn.execute(
                user_club.update()
                .where(
                    user_club.c.user_id == user_id,
                    user_club.c.club_id == club_id,
                    user_club.c.role == "athlete",
                )
                .values(club_role="parent")
            )


def upgrade() -> None:
    with op.batch_alter_table("user_club") as batch:
        batch.add_column(sa.Column("club_role", sa.String(length=16), nullable=True))
        batch.add_column(
            sa.Column("inherit_defaults", sa.Boolean(), nullable=False, server_default=sa.false())
        )
    with op.batch_alter_table("invitation") as batch:
        batch.add_column(sa.Column("club_role", sa.String(length=16), nullable=True))
    op.create_table(
        "role_grant",
        sa.Column("club_id", sa.String(length=26), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("resource", sa.String(length=64), nullable=False),
        sa.Column("level", sa.String(length=16), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.String(length=26), nullable=True),
        sa.Column("id", sa.String(length=26), nullable=False),
        sa.ForeignKeyConstraint(
            ["club_id"], ["club.id"], name=op.f("fk_role_grant_club_id_club"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_role_grant")),
        sa.UniqueConstraint("club_id", "role", "resource", name=op.f("uq_role_grant_club_id")),
    )
    conn = op.get_bind()
    conn.execute(user_club.update().where(user_club.c.role == "admin").values(club_role="admin"))
    _migrate_coaches(conn)
    _migrate_cabinets(conn)
    conn.execute(
        invitation.update()
        .where(
            invitation.c.role == "coach",
            invitation.c.preset.is_(None),
            invitation.c.accepted_at.is_(None),
            invitation.c.revoked_at.is_(None),
        )
        .values(preset="none")
    )
    with op.batch_alter_table("user_club") as batch:
        batch.alter_column("club_role", existing_type=sa.String(length=16), nullable=False)
        batch.alter_column("inherit_defaults", existing_type=sa.Boolean(), server_default=None)
        batch.create_check_constraint("club_role_tier", TIER_CHECK)


def downgrade() -> None:
    conn = op.get_bind()
    inheriting = conn.execute(
        sa.select(user_club.c.user_id, user_club.c.club_id, user_club.c.club_role).where(
            user_club.c.role == "coach", user_club.c.inherit_defaults.is_(True)
        )
    ).all()
    for user_id, club_id, role in inheriting:
        if role not in ROLES:
            continue
        changed = {
            r.resource: r.level
            for r in conn.execute(
                sa.select(role_grant.c.resource, role_grant.c.level).where(
                    role_grant.c.club_id == club_id, role_grant.c.role == role
                )
            )
        }
        own = _own_levels(conn, club_id, user_id)
        for resource in sorted(set(DEFAULTS) | set(changed)):
            if resource in own:
                continue
            level = changed.get(resource) or default_level(role, resource)
            if level and level != "none":
                _add_grant(conn, club_id, user_id, resource, level)
    op.drop_table("role_grant")
    # A waiting invitation to a staff role keeps it as the preset that role came from;
    # one with a preset of its own (viewer, none) keeps that.
    for preset, role in PRESET_ROLES.items():
        conn.execute(
            invitation.update()
            .where(
                invitation.c.role == "coach",
                invitation.c.club_role == role,
                invitation.c.preset.is_(None),
            )
            .values(preset=preset)
        )
    with op.batch_alter_table("invitation") as batch:
        batch.drop_column("club_role")
    with op.batch_alter_table("user_club") as batch:
        batch.drop_constraint("club_role_tier", type_="check")
        batch.drop_column("inherit_defaults")
        batch.drop_column("club_role")
