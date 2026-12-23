"""Default rights of the staff roles and the rights a person actually has.

The effective level of a coach-tier person (head coach, coach, assistant) for a resource:

1. the person's own level (a ``permission_grant`` row), else
2. the club's level for the person's role (a ``role_grant`` row), else
3. the role's built-in default (``BUILT_IN``), lowered to what the resource supports.

Steps 2 and 3 apply only while the membership inherits the defaults
(``UserClub.inherit_defaults``); otherwise a missing row is "none", as before the roles.
``decide()`` still has the last word: the coach tier never deletes, restores, purges or
approves, whatever the level.

Rows whose resource is an administrator's right (``admin.*``, ``rbac.admin_rights``) are
the super-administrator's business: nothing here reads, changes or removes them.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.context import Actor
from app.core.errors import ValidationFailed
from app.core.models import (
    COACH_CLUB_ROLES,
    ClubRole,
    PermissionGrant,
    Role,
    RoleGrant,
    UserClub,
)
from app.core.rbac import presets
from app.core.rbac.admin_rights import (
    ADMIN_PREFIX,
    DENIED_MESSAGE,
    SUPERADMIN_ONLY_MESSAGE,
    has_admin_right,
    is_admin_right,
)
from app.core.rbac.permissions import Level, Resource, resources
from app.core.rbac.service import PermissionDenied


def _preset(key: str) -> presets.Preset:
    found = presets.get(key)
    assert found is not None
    return found


# Built from the presets the roles replace (owner's decision Q2).
BUILT_IN: dict[ClubRole, presets.Preset] = {
    ClubRole.HEAD_COACH: _preset("head"),
    ClubRole.COACH: _preset("coach"),
    ClubRole.ASSISTANT: _preset("assistant"),
    ClubRole.RECEPTION: _preset("reception"),
}


def built_in_level(role: ClubRole, resource: Resource | None) -> Level:
    preset = BUILT_IN.get(role)
    if preset is None or resource is None or resource.admin_only:
        return Level.NONE
    return presets.level_for(preset, resource)


def club_levels(session: Session, club_id: str, role: ClubRole) -> dict[str, Level]:
    """The club's changes to the role's defaults, by resource key."""
    rows = session.scalars(
        select(RoleGrant).where(RoleGrant.club_id == club_id, RoleGrant.role == role.value)
    )
    return {r.resource: Level(r.level) for r in rows}


def supported(resource_key: str, level: Level) -> Level:
    """A stored level lowered to what the resource supports now (e.g. "write" on a
    resource that became read-only reads as "read")."""
    res = resources.get(resource_key)
    return res.clamp(level) if res is not None else level


def role_level(role: ClubRole, resource_key: str, changed: dict[str, Level] | None = None) -> Level:
    """The role's default for a resource: the club's change, else the built-in one."""
    if changed and resource_key in changed:
        return supported(resource_key, changed[resource_key])
    return built_in_level(role, resources.get(resource_key))


@dataclass
class Rights:
    """Everything needed to answer "which level" for one coach-tier membership."""

    role: ClubRole
    inherit: bool
    own: dict[str, Level]
    changed: dict[str, Level]

    def level(self, resource_key: str) -> Level:
        if resource_key in self.own:
            return supported(resource_key, self.own[resource_key])
        if not self.inherit:
            return Level.NONE
        return role_level(self.role, resource_key, self.changed)

    def is_own(self, resource_key: str) -> bool:
        return resource_key in self.own


def load_rights(session: Session, club_id: str, user_id: str) -> Rights | None:
    """The rights of a coach-tier member of the club; None for anybody else."""
    membership = session.get(UserClub, (user_id, club_id))
    if membership is None or membership.role != Role.COACH.value:
        return None
    role = membership.club_role_enum
    own = {
        g.resource: Level(g.level)
        for g in session.scalars(
            select(PermissionGrant).where(
                PermissionGrant.club_id == club_id,
                PermissionGrant.user_id == user_id,
                PermissionGrant.resource.not_like(ADMIN_PREFIX + "%"),
            )
        )
    }
    inherit = bool(membership.inherit_defaults)
    changed = club_levels(session, club_id, role) if inherit else {}
    return Rights(role, inherit, own, changed)


def valid_level(resource_key: str, level: str) -> tuple[Resource, Level]:
    """The resource and the level an administrator may store for it (only the levels
    the resource supports, see ``Resource.levels``)."""
    res = resources.get(resource_key)
    if res is None or res.admin_only:
        raise ValidationFailed({"resource": "validation.invalid_choice"})
    try:
        lvl = Level(level)
    except ValueError as e:
        raise ValidationFailed({"level": "validation.invalid_choice"}) from e
    if lvl not in res.levels:
        key = "on_off" if res.on_off else "no_propose" if lvl == Level.PROPOSE else "read_only"
        raise ValidationFailed({"level": f"admin.permissions.error.{key}"})
    return res, lvl


def _coach_role(role: str) -> ClubRole:
    try:
        found = ClubRole(role)
    except ValueError as e:
        raise ValidationFailed({"role": "validation.invalid_choice"}) from e
    if found not in COACH_CLUB_ROLES:
        raise ValidationFailed({"role": "validation.invalid_choice"})
    return found


def guard_person(actor: Actor, membership: UserClub) -> None:
    """Nobody but the super-administrator changes their own coach levels, nor those of a
    coach with the administrator's powers: such a coach would raise his own (Q8)."""
    if actor.is_superadmin:
        return
    if membership.user_id == actor.user_id or membership.admin_rights:
        raise PermissionDenied("admin.permissions", SUPERADMIN_ONLY_MESSAGE)


def guard_role(db: Session, actor: Actor, role: ClubRole) -> None:
    """A coach with the administrator's powers does not change the defaults of the role
    he holds himself: they apply to him too (Q8). The super-administrator may."""
    if actor.is_superadmin or actor.user_id is None or actor.club_id is None:
        return
    own = db.get(UserClub, (actor.user_id, actor.club_id))
    if own is not None and own.admin_rights and own.club_role_enum == role:
        raise PermissionDenied("admin.permissions", SUPERADMIN_ONLY_MESSAGE)


def guard_giving(db: Session, actor: Actor, res: Resource | None) -> None:
    """What an administrator needs a right of their own for (``Resource.admin_right``) is
    given to others only by those who have it."""
    right = res.admin_right if res is not None else ""
    if right and not has_admin_right(db, actor, right, Level.WRITE):
        raise PermissionDenied(right, DENIED_MESSAGE)


class RoleRightsService:
    """The administrator's side: the roles' defaults and the people's own levels. Every
    change is in the audit log (``role_grant`` and ``permission_grant`` are audited; a
    reset of a person adds one entry naming them)."""

    def __init__(self, db: Session, actor: Actor) -> None:
        if not actor.is_admin:
            raise PermissionDenied("admin.permissions")
        assert actor.club_id is not None
        self.db = db
        self.actor = actor
        self.club_id: str = actor.club_id

    # ---- the roles' defaults ------------------------------------------------------------

    def role_levels(self, role: ClubRole, keys: Iterable[str]) -> dict[str, tuple[Level, bool]]:
        """(level, changed by the club) for each resource key."""
        changed = club_levels(self.db, self.club_id, role)
        return {k: (role_level(role, k, changed), k in changed) for k in keys}

    def set_role_level(self, role: str, resource_key: str, level: str) -> Level:
        """Change the role's default for the club. Back to the built-in level, the club's
        row goes away, so the matrix marks only real changes."""
        club_role = _coach_role(role)
        res, lvl = valid_level(resource_key, level)
        guard_role(self.db, self.actor, club_role)
        guard_giving(self.db, self.actor, res)
        row = self.db.scalar(
            select(RoleGrant).where(
                RoleGrant.club_id == self.club_id,
                RoleGrant.role == club_role.value,
                RoleGrant.resource == resource_key,
            )
        )
        if lvl == built_in_level(club_role, res):
            if row is not None:
                self.db.delete(row)
        elif row is None:
            self.db.add(
                RoleGrant(
                    club_id=self.club_id,
                    role=club_role.value,
                    resource=resource_key,
                    level=lvl.value,
                    updated_by=self.actor.user_id,
                )
            )
        elif row.level != lvl.value:
            row.level = lvl.value
            row.updated_by = self.actor.user_id
        self._clamp([resource_key])
        self.db.commit()
        return lvl

    def _clamp(self, keys: list[str], user_id: str | None = None) -> None:
        """A helper never has more than his coach (``rbac.appoint``)."""
        from app.core.rbac.appoint import clamp_appointees, clamp_club

        if user_id is None:
            clamp_club(self.db, self.club_id, self.actor.user_id, keys)
        else:
            clamp_appointees(self.db, self.club_id, user_id, self.actor.user_id, keys or None)

    def reset_role_level(self, role: str, resource_key: str) -> Level:
        """Back to the built-in default."""
        club_role = _coach_role(role)
        res = resources.get(resource_key)
        if res is None or res.admin_only:
            raise ValidationFailed({"resource": "validation.invalid_choice"})
        guard_role(self.db, self.actor, club_role)
        guard_giving(self.db, self.actor, res)
        for row in self.db.scalars(
            select(RoleGrant).where(
                RoleGrant.club_id == self.club_id,
                RoleGrant.role == club_role.value,
                RoleGrant.resource == resource_key,
            )
        ):
            self.db.delete(row)
        self._clamp([resource_key])
        self.db.commit()
        return built_in_level(club_role, res)

    # ---- one person -----------------------------------------------------------------------

    def _coach_membership(self, user_id: str) -> UserClub:
        membership = self.db.get(UserClub, (user_id, self.club_id))
        if membership is None or membership.role != Role.COACH.value:
            raise ValidationFailed({"user": "admin.permissions.error.not_coach"})
        return membership

    def rights(self, user_id: str) -> Rights:
        self._coach_membership(user_id)
        found = load_rights(self.db, self.club_id, user_id)
        assert found is not None
        return found

    def clear_own_level(self, user_id: str, resource_key: str) -> Level:
        """Drop the person's own level: the role's default applies again. Returns the
        level the person has now."""
        membership = self._coach_membership(user_id)
        guard_person(self.actor, membership)
        if is_admin_right(resource_key):
            raise ValidationFailed({"resource": "validation.invalid_choice"})
        guard_giving(self.db, self.actor, resources.get(resource_key))
        for g in self.db.scalars(
            select(PermissionGrant).where(
                PermissionGrant.club_id == self.club_id,
                PermissionGrant.user_id == user_id,
                PermissionGrant.resource == resource_key,
            )
        ):
            self.db.delete(g)
        self._clamp([resource_key], user_id)
        self.db.commit()
        if not membership.inherit_defaults:
            return Level.NONE
        return role_level(
            membership.club_role_enum,
            resource_key,
            club_levels(self.db, self.club_id, membership.club_role_enum),
        )

    def reset_person(self, user_id: str, *, commit: bool = True) -> None:
        """All of the person's own levels go; the role's defaults apply from now on."""
        membership = self._coach_membership(user_id)
        guard_person(self.actor, membership)
        role = membership.club_role_enum
        changed, now = club_levels(self.db, self.club_id, role), self.rights(user_id)
        for res in (r for r in resources.all() if r.admin_right):
            # The role's default may be more than the person has.
            if now.level(res.key).rank < role_level(role, res.key, changed).rank:
                guard_giving(self.db, self.actor, res)
        drop_own_levels(self.db, self.club_id, membership)
        record(
            self.db,
            "permission_reset",
            "user",
            user_id,
            summary=membership.club_role_enum.value,
        )
        self._clamp([], user_id)
        if commit:
            self.db.commit()


def drop_own_levels(db: Session, club_id: str, membership: UserClub) -> None:
    """Remove a person's own levels and let the role's defaults apply (a change of the
    staff role does this too, so a narrower role never keeps a wider level). The caller
    records the reason and commits."""
    # One by one, so that the audit hook writes each removed level.
    for g in db.scalars(
        select(PermissionGrant).where(
            PermissionGrant.club_id == club_id,
            PermissionGrant.user_id == membership.user_id,
            PermissionGrant.resource.not_like(ADMIN_PREFIX + "%"),
        )
    ):
        db.delete(g)
    membership.inherit_defaults = True


def drop_admin_levels(db: Session, club_id: str, user_id: str) -> None:
    """Remove a person's own ``admin.*`` levels when they lose the administrator's
    powers, so getting them back later starts from the defaults. One by one, so that
    the audit hook writes each removed level; the caller commits."""
    for g in db.scalars(
        select(PermissionGrant).where(
            PermissionGrant.club_id == club_id,
            PermissionGrant.user_id == user_id,
            PermissionGrant.resource.like(ADMIN_PREFIX + "%"),
        )
    ):
        db.delete(g)
