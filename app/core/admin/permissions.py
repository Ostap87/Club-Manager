"""Settings page "coaches' rights" (``/admin/permissions``): the matrix of each
coach-tier person's levels and the roles' defaults (web + API) and its service."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import Form, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.admin.common import _cell_error, _unprocessable
from app.core.admin.functions import AREAS, area_label_key
from app.core.audit.service import record
from app.core.auth.confirm import Confirmed
from app.core.auth.deps import AdminActor, DbSession
from app.core.context import Actor
from app.core.errors import ValidationFailed
from app.core.models import COACH_CLUB_ROLES, ClubRole, PermissionGrant, Role, User, UserClub
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac import presets
from app.core.rbac.admin_rights import ADMIN_PREFIX, visible_users
from app.core.rbac.appoint import clamp_appointees
from app.core.rbac.defaults import (
    Rights,
    RoleRightsService,
    built_in_level,
    guard_giving,
    guard_person,
    load_rights,
    valid_level,
)
from app.core.rbac.permissions import Level, Resource, resources
from app.core.rbac.presets import PRESETS, level_for
from app.core.rbac.service import PermissionDenied
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect

# Mounted under the admin routers (``app/core/admin/router.py``), which add the admin
# area's guard: /admin{path} and /api/v1/admin{path}.
web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["admin"])

LEVELS = [lvl.value for lvl in Level]
# ``?coach=role:<role>``: the one-coach list shows a role's defaults instead of a person.
ROLE_PREFIX = "role:"
# Where a level select sits (the ids of the two views must differ): the table, the list.
PLACES = ("t", "l")


# ---- service ------------------------------------------------------------------------------


@dataclass
class MatrixRow:
    resource: Resource
    module_label_key: str


@dataclass
class Subject:
    """Whose levels the one-coach list shows: a coach-tier person, or a role's defaults
    for the club. ``levels``: (level, own or changed by the club) per resource key."""

    key: str
    user: User | None
    role: ClubRole
    levels: dict[str, tuple[Level, bool]]


class PermissionMatrixService:
    def __init__(self, db: Session, actor: Actor) -> None:
        if not actor.is_admin:
            raise PermissionDenied("admin.permissions")
        assert actor.club_id is not None
        self.db = db
        self.actor = actor
        self.club_id: str = actor.club_id

    def rows(self) -> list[MatrixRow]:
        access = ModuleAccess(self.db, self.club_id)
        out: list[MatrixRow] = []
        for spec in registry.all():
            if not access.is_enabled(spec.name):
                continue
            out.extend(MatrixRow(r, spec.label_key) for r in spec.resources if not r.admin_only)
        return out

    def coaches(self) -> list[User]:
        """Everybody of the coach tier: head coaches, coaches and assistants."""
        return list(
            self.db.scalars(
                select(User)
                .join(UserClub, UserClub.user_id == User.id)
                .where(
                    UserClub.club_id == self.club_id,
                    UserClub.role == Role.COACH.value,
                    User.deleted_at.is_(None),
                    visible_users(self.actor),
                )
                .order_by(User.display_name)
            )
        )

    def rights(self, users: list[User]) -> dict[str, Rights]:
        """Each person's levels as the matrix shows them: own, or the role's default."""
        out: dict[str, Rights] = {}
        for user in users:
            found = load_rights(self.db, self.club_id, user.id)
            if found is not None:
                out[user.id] = found
        return out

    def grants(self) -> dict[tuple[str, str], Level]:
        rows = self.db.scalars(
            select(PermissionGrant).where(
                PermissionGrant.club_id == self.club_id,
                PermissionGrant.resource.not_like(ADMIN_PREFIX + "%"),
            )
        )
        return {(g.user_id, g.resource): Level(g.level) for g in rows}

    def live_coach(self, user_id: str) -> None:
        """Only a coach the matrix lists can be changed: not a deleted account, and not
        one the actor may not see (``visible_users``)."""
        found = self.db.scalar(
            select(User.id).where(
                User.id == user_id, User.deleted_at.is_(None), visible_users(self.actor)
            )
        )
        if found is None:
            raise ValidationFailed({"user": "admin.permissions.error.not_coach"})

    def set_level(self, user_id: str, resource_key: str, level: str) -> Level:
        res, lvl = valid_level(resource_key, level)
        self.live_coach(user_id)
        membership = self.db.get(UserClub, (user_id, self.club_id))
        if membership is None or membership.role != Role.COACH.value:
            raise ValidationFailed({"user": "admin.permissions.error.not_coach"})
        guard_person(self.actor, membership)
        guard_giving(self.db, self.actor, res)
        grant = self.db.scalar(
            select(PermissionGrant).where(
                PermissionGrant.club_id == self.club_id,
                PermissionGrant.user_id == user_id,
                PermissionGrant.resource == resource_key,
            )
        )
        if grant is None:
            grant = PermissionGrant(
                club_id=self.club_id, user_id=user_id, resource=resource_key, level=lvl.value
            )
            self.db.add(grant)
        elif grant.level != lvl.value:
            grant.level = lvl.value
        grant.updated_by = self.actor.user_id
        clamp_appointees(self.db, self.club_id, user_id, self.actor.user_id, [resource_key])
        self.db.commit()
        return lvl

    def apply_preset(self, user_id: str, preset_key: str) -> dict[str, Level]:
        """Replace all levels of one coach with a ready-made set (see ``rbac.presets``).
        Each changed grant is audited as usual, plus one entry naming the preset.

        Deprecated by the roles (owner's decision Q2): the levels become the person's
        own, and the role's defaults stop applying to them (no level means none, as the
        preset says)."""
        preset = presets.get(preset_key)
        if preset is None:
            raise ValidationFailed({"preset": "validation.invalid_choice"})
        self.live_coach(user_id)
        membership = self.db.get(UserClub, (user_id, self.club_id))
        if membership is None or membership.role != Role.COACH.value:
            raise ValidationFailed({"user": "admin.permissions.error.not_coach"})
        guard_person(self.actor, membership)
        existing = {
            g.resource: g
            for g in self.db.scalars(
                select(PermissionGrant).where(
                    PermissionGrant.club_id == self.club_id,
                    PermissionGrant.user_id == user_id,
                    PermissionGrant.resource.not_like(ADMIN_PREFIX + "%"),
                )
            )
        }
        out: dict[str, Level] = {}
        for row in self.rows():
            level = presets.level_for(preset, row.resource)
            out[row.resource.key] = level
            grant = existing.get(row.resource.key)
            if grant is None:
                if level == Level.NONE:
                    continue  # no grant already means "none"
                grant = PermissionGrant(
                    club_id=self.club_id,
                    user_id=user_id,
                    resource=row.resource.key,
                    level=level.value,
                )
                self.db.add(grant)
            elif grant.level != level.value:
                grant.level = level.value
            else:
                continue
            grant.updated_by = self.actor.user_id
        # Grants for resources that are not in the matrix right now (a module switched
        # off for the club): the preset replaces them too, or they would silently come
        # back when the module is enabled again.
        for key, grant in existing.items():
            if key in out:
                continue
            res = resources.get(key)
            known = res is not None and not res.admin_only
            level = presets.level_for(preset, res) if known and res else Level.NONE
            if grant.level != level.value:
                grant.level = level.value
                grant.updated_by = self.actor.user_id
        membership.inherit_defaults = False
        record(self.db, "permission_preset", "user", user_id, summary=preset.key)
        clamp_appointees(self.db, self.club_id, user_id, self.actor.user_id)
        self.db.commit()
        return out


# ---- web ----------------------------------------------------------------------------------


def _groups(rows: list[MatrixRow]) -> list[tuple[str, list[MatrixRow]]]:
    """The rows by function, in the order of the matrix."""
    out: list[tuple[str, list[MatrixRow]]] = []
    for row in rows:
        if not out or out[-1][0] != row.module_label_key:
            out.append((row.module_label_key, []))
        out[-1][1].append(row)
    return out


def _areas(
    groups: list[tuple[str, list[MatrixRow]]],
) -> list[tuple[str, list[tuple[str, list[MatrixRow]]]]]:
    """The groups of the matrix under the parts of the menu, for the list of one coach."""
    areas = {spec.label_key: spec.function_area for spec in registry.all()}
    found: dict[str, list[tuple[str, list[MatrixRow]]]] = {}
    for label_key, rows in groups:
        found.setdefault(areas.get(label_key, AREAS[0]), []).append((label_key, rows))
    order = [*AREAS, *(a for a in found if a not in AREAS)]
    return [(area_label_key(a), found[a]) for a in order if a in found]


def _subject(
    key: str,
    coaches: list[User],
    rights: dict[str, Rights],
    role_levels: dict[ClubRole, dict[str, tuple[Level, bool]]],
    keys: list[str],
) -> Subject | None:
    """``?coach=``: a coach of this club the actor may see, or ``role:<role>``."""
    if key.startswith(ROLE_PREFIX):
        role = next((r for r in COACH_CLUB_ROLES if ROLE_PREFIX + r.value == key), None)
        return None if role is None else Subject(key, None, role, role_levels[role])
    user = next((c for c in coaches if c.id == key), None)
    if user is None or user.id not in rights:
        return None
    found = rights[user.id]
    levels = {k: (found.level(k), found.is_own(k)) for k in keys}
    return Subject(key, user, found.role, levels)


@web.get("/permissions")
def permissions_page(
    page: PageDep, db: DbSession, actor: AdminActor, view: str = "", coach: str = ""
) -> Response:
    """Two views of the same levels (settings.md 4.4): the table of every coach, and the
    list of one coach (``?coach=``). Without a parameter both are rendered and the width
    decides which is seen; ``?view=all`` shows the table from 768 px."""
    svc = PermissionMatrixService(db, actor)
    rows = svc.rows()
    keys = [r.resource.key for r in rows]
    roles = RoleRightsService(db, actor)
    coaches = svc.coaches()
    rights = svc.rights(coaches)
    role_levels = {role: roles.role_levels(role, keys) for role in COACH_CLUB_ROLES}
    if coach:
        subject = _subject(coach, coaches, rights, role_levels, keys)
        if subject is None:
            raise HTTPException(404)
        mode = "one"
    else:
        first = coaches[0].id if coaches else ROLE_PREFIX + COACH_CLUB_ROLES[0].value
        subject = _subject(first, coaches, rights, role_levels, keys)
        mode = "all" if view == "all" else "both"
    return page.render(
        "core/admin/permissions.html",
        rows=rows,
        groups=_groups(rows),
        areas=_areas(_groups(rows)),
        roles=list(COACH_CLUB_ROLES),
        role_levels=role_levels,
        coaches=coaches,
        rights=rights,
        subject=subject,
        mode=mode,
        role_prefix=ROLE_PREFIX,
        levels=LEVELS,
        tab="permissions",
    )


def _cell(
    page: Any,
    resource: str,
    level: Level,
    *,
    user_id: str | None = None,
    role: str | None = None,
    marked: bool = False,
    at: str = "",
    db: Session | None = None,
) -> Response:
    """One cell of the matrix, after a change. ``marked``: the person's own level, or the
    club's change of the role's default. ``at``: the view the cell is in (``PLACES``),
    so that the new select keeps the id, and with it the focus, of the old one."""
    res = resources.get(resource)
    person = db.get(User, user_id) if db is not None and user_id else None
    return page.render(  # type: ignore[no-any-return]
        "core/admin/_level_select.html",
        user_id=user_id,
        role=role,
        resource=resource,
        resource_label_key=res.label_key if res else resource,
        coach_name=person.display_name if person else "",
        at=at if at in PLACES else PLACES[0],
        level=level,
        marked=marked,
        levels=res.level_values if res else [],
        level_labels=dict(res.level_labels) if res else {},
    )


@web.post("/permissions")
def permissions_set(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    user_id: Annotated[str, Form()],
    resource: Annotated[str, Form()],
    level: Annotated[str, Form()],
    _confirmed: Confirmed,
    at: Annotated[str, Form(max_length=1)] = "",
) -> Response:
    """A person's own level for one resource."""
    try:
        lvl = PermissionMatrixService(db, actor).set_level(user_id, resource, level)
    except ValidationFailed as e:
        db.rollback()
        return _cell_error(page, e)
    cell = _cell(page, resource, lvl, user_id=user_id, marked=True, at=at, db=db)
    return page.toast(cell, "admin.permissions.saved")


@web.post("/permissions/clear")
def permissions_clear(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    user_id: Annotated[str, Form()],
    resource: Annotated[str, Form()],
    _confirmed: Confirmed,
    at: Annotated[str, Form(max_length=1)] = "",
) -> Response:
    """Drop a person's own level: the role's default applies again."""
    try:
        PermissionMatrixService(db, actor).live_coach(user_id)
        lvl = RoleRightsService(db, actor).clear_own_level(user_id, resource)
    except ValidationFailed as e:
        db.rollback()
        return _cell_error(page, e)
    cell = _cell(page, resource, lvl, user_id=user_id, at=at, db=db)
    return page.toast(cell, "admin.permissions.cleared")


@web.post("/permissions/reset")
def permissions_reset(
    db: DbSession,
    actor: AdminActor,
    _confirmed: Confirmed,
    user_id: Annotated[str, Form()] = "",
    at: Annotated[str, Form(max_length=1)] = "",
) -> Response:
    """All of a person's own levels go: the role's defaults apply. From the list of one
    coach (``at=l``) the page comes back to that coach; after a refusal to the page
    itself, as the coach may be gone from it."""
    try:
        PermissionMatrixService(db, actor).live_coach(user_id)
        RoleRightsService(db, actor).reset_person(user_id)
    except ValidationFailed as e:
        db.rollback()
        return redirect("/admin/permissions", flash=("error", next(iter(e.errors.values()))))
    back = f"/admin/permissions?coach={quote(user_id)}" if at == "l" else "/admin/permissions"
    return redirect(back, flash=("success", "admin.permissions.reset_done"))


@web.post("/permissions/roles")
def permissions_role_set(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    role: Annotated[str, Form()],
    resource: Annotated[str, Form()],
    level: Annotated[str, Form()],
    _confirmed: Confirmed,
    at: Annotated[str, Form(max_length=1)] = "",
) -> Response:
    """The role's default for one resource, for the whole club."""
    try:
        lvl = RoleRightsService(db, actor).set_role_level(role, resource, level)
    except ValidationFailed as e:
        db.rollback()
        return _cell_error(page, e)
    changed = lvl != built_in_level(ClubRole(role), resources.get(resource))
    cell = _cell(page, resource, lvl, role=role, marked=changed, at=at)
    return page.toast(cell, "admin.permissions.saved")


@web.post("/permissions/roles/reset")
def permissions_role_reset(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    role: Annotated[str, Form()],
    resource: Annotated[str, Form()],
    _confirmed: Confirmed,
    at: Annotated[str, Form(max_length=1)] = "",
) -> Response:
    """The role's built-in default again."""
    try:
        lvl = RoleRightsService(db, actor).reset_role_level(role, resource)
    except ValidationFailed as e:
        db.rollback()
        return _cell_error(page, e)
    cell = _cell(page, resource, lvl, role=role, at=at)
    return page.toast(cell, "admin.permissions.cleared")


# ---- API ----------------------------------------------------------------------------------


class GrantIn(BaseModel):
    user_id: str
    resource: str
    level: str


@api.get("/permissions")
def api_permissions(db: DbSession, actor: AdminActor) -> dict[str, Any]:
    """Each coach-tier person's levels: their own where set (``own``), else their role's
    default (unless ``inherit`` is false: a person from before the roles whose preset is
    not known has only their own levels). ``resource_levels``: the levels each resource
    supports (a read-only resource offers only "none" and "read")."""
    svc = PermissionMatrixService(db, actor)
    rows = svc.rows()
    keys = [r.resource.key for r in rows]
    coaches = svc.coaches()
    rights = svc.rights(coaches)
    return {
        "resources": keys,
        "resource_levels": {r.resource.key: r.resource.level_values for r in rows},
        "coaches": [
            {
                "id": c.id,
                "display_name": c.display_name,
                "role": rights[c.id].role.value,
                "inherit": rights[c.id].inherit,
                "levels": {k: rights[c.id].level(k).value for k in keys},
                "own": [k for k in keys if rights[c.id].is_own(k)],
            }
            for c in coaches
        ],
    }


@api.put("/permissions", status_code=204)
def api_permission_set(
    body: GrantIn, db: DbSession, actor: AdminActor, _confirmed: Confirmed
) -> Response:
    """Set a person's own level (it wins over the role's default)."""
    try:
        PermissionMatrixService(db, actor).set_level(body.user_id, body.resource, body.level)
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return Response(status_code=204)


@api.delete("/permissions/{user_id}/{resource}")
def api_permission_clear(
    user_id: str, resource: str, db: DbSession, actor: AdminActor, _confirmed: Confirmed
) -> dict[str, str]:
    """Drop a person's own level; returns the level they have now (the role's)."""
    try:
        PermissionMatrixService(db, actor).live_coach(user_id)
        level = RoleRightsService(db, actor).clear_own_level(user_id, resource)
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return {"level": level.value}


@api.post("/permissions/{user_id}/reset", status_code=204)
def api_permission_reset(
    user_id: str, db: DbSession, actor: AdminActor, _confirmed: Confirmed
) -> Response:
    """Drop all of a person's own levels: their role's defaults apply."""
    try:
        PermissionMatrixService(db, actor).live_coach(user_id)
        RoleRightsService(db, actor).reset_person(user_id)
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return Response(status_code=204)


class RoleLevelIn(BaseModel):
    resource: str
    level: str


def _role(role: str) -> ClubRole:
    if role not in {r.value for r in COACH_CLUB_ROLES}:
        raise HTTPException(404)
    return ClubRole(role)


@api.get("/roles")
def api_roles(db: DbSession, actor: AdminActor) -> list[dict[str, Any]]:
    """The roles with default rights (head coach, coach, assistant): the level of each
    resource and which of them the club changed (``changed``)."""
    keys = [r.resource.key for r in PermissionMatrixService(db, actor).rows()]
    svc = RoleRightsService(db, actor)
    out = []
    for role in COACH_CLUB_ROLES:
        levels = svc.role_levels(role, keys)
        out.append(
            {
                "role": role.value,
                "levels": {k: lvl.value for k, (lvl, _changed) in levels.items()},
                "changed": [k for k, (_lvl, changed) in levels.items() if changed],
            }
        )
    return out


@api.put("/roles/{role}/permissions")
def api_role_level_set(
    role: str, body: RoleLevelIn, db: DbSession, actor: AdminActor, _confirmed: Confirmed
) -> dict[str, str]:
    """Change the role's default for one resource (every person of the role without an
    own level for it gets it)."""
    found = _role(role)
    try:
        level = RoleRightsService(db, actor).set_role_level(found, body.resource, body.level)
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return {"level": level.value}


@api.delete("/roles/{role}/permissions/{resource}")
def api_role_level_reset(
    role: str, resource: str, db: DbSession, actor: AdminActor, _confirmed: Confirmed
) -> dict[str, str]:
    """Back to the role's built-in default."""
    found = _role(role)
    try:
        level = RoleRightsService(db, actor).reset_role_level(found, resource)
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return {"level": level.value}


class PresetIn(BaseModel):
    user_id: str
    preset: str = Field(max_length=32)


@api.get("/permissions/presets", deprecated=True)
def api_permission_presets(db: DbSession, actor: AdminActor) -> list[dict[str, Any]]:
    """Deprecated (the roles replace the presets): ready-made sets and the level each
    gives for every resource of the matrix."""
    rows = PermissionMatrixService(db, actor).rows()
    return [
        {
            "key": p.key,
            "levels": {r.resource.key: level_for(p, r.resource).value for r in rows},
        }
        for p in PRESETS
    ]


@api.post("/permissions/preset", deprecated=True)
def api_permission_preset(
    body: PresetIn, db: DbSession, actor: AdminActor, _confirmed: Confirmed
) -> dict[str, str]:
    """Deprecated (the roles replace the presets): replace all levels of one coach with a
    ready-made set, which become the person's own; returns the new levels."""
    try:
        levels = PermissionMatrixService(db, actor).apply_preset(body.user_id, body.preset)
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return {key: level.value for key, level in levels.items()}
