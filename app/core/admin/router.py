"""Admin area: users, permission matrix, module toggles, audit log (web + API)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core import ui
from app.core.admin import backups, options, trash
from app.core.admin.audit_view import AuditView
from app.core.admin.service import (
    AdminRightsService,
    AuditFilter,
    AuditQueryService,
    ModuleToggleService,
    PermissionMatrixService,
    UserAdminService,
    ValidationFailed,
)
from app.core.audit import export as audit_export
from app.core.auth.deps import AdminActor, AdminArea, DbSession, SettingsDep
from app.core.config import Settings
from app.core.context import Actor
from app.core.invitations.links import stashed_link
from app.core.invitations.service import InvitationService, state_of
from app.core.models import COACH_CLUB_ROLES, ClubRole, Role
from app.core.modules.registry import actor_role_label
from app.core.rbac.admin_rights import ADMIN_RIGHTS, BY_KEY
from app.core.rbac.defaults import RoleRightsService, built_in_level
from app.core.rbac.permissions import Level, resources
from app.core.rbac.presets import PRESETS, level_for
from app.core.web.templating import PageDep, build_admin_tabs, redirect

web = APIRouter(prefix="/admin", include_in_schema=False, dependencies=[AdminArea])
api = APIRouter(prefix="/api/v1/admin", tags=["admin"], dependencies=[AdminArea])

LEVELS = [lvl.value for lvl in Level]


# ---- web: users -------------------------------------------------------------------------


@web.get("")
def admin_home(db: DbSession, actor: AdminActor) -> Response:
    """The first section of the admin area the administrator may open."""
    tabs = build_admin_tabs(db, actor)
    return redirect(tabs[0].href if tabs else "/")


def render_users(
    page: Any,
    db: Any,
    settings: Any,
    actor: Any,
    *,
    status_code: int = 200,
    show_deleted: bool = False,
    **extra: Any,
) -> Response:
    """The users page: accounts, waiting invitations and the two dialogs."""
    svc = UserAdminService(db, actor, settings)
    invites = InvitationService(db, settings)
    rows = svc.list(include_deleted=show_deleted)
    roles = svc.roles()
    staff_options = [
        option
        for option in invites.options(actor.club_id)
        if {ClubRole(r).tier.value for r in roles} & set(option.roles)
    ]
    context: dict[str, Any] = {
        "rows": rows,
        # How each person's role is named, as in their own user menu (``actor_role_label``).
        "role_keys": {
            row.user.id: actor_role_label(
                db,
                Actor(
                    row.user.id,
                    row.user.display_name,
                    actor.club_id,
                    row.role,
                    is_superadmin=row.user.is_superadmin,
                    club_role=row.club_role,
                ),
            )
            for row in rows
        },
        "show_deleted": show_deleted,
        "roles": roles,
        "errors": {},
        "form": {},
        "tab": "users",
        "invitations": [
            (inv, state_of(inv), invites.describe(inv)) for inv in invites.waiting(actor)
        ],
        # The dialog invites staff; an option shows for the roles of its tiers.
        "invite_options": [(option, option.choices(db, actor.club_id)) for option in staff_options],
        "option_roles": {
            option.key: [r for r in roles if ClubRole(r).tier.value in option.roles]
            for option in staff_options
        },
        "invite_hours": settings.invite_hours,
        "invite_errors": {},
        "invite_form": {},
    }
    context.update(extra)
    return page.render(  # type: ignore[no-any-return]
        "core/admin/users.html", status_code=status_code, **context
    )


@web.get("/users")
def users_page(
    request: Request,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    actor: AdminActor,
    deleted: bool = False,
) -> Response:
    return render_users(
        page,
        db,
        settings,
        actor,
        show_deleted=deleted,
        new_link=stashed_link(request, db, settings, actor),
    )


@web.post("/users")
def users_create(
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    actor: AdminActor,
    username: Annotated[str, Form(max_length=64)] = "",
    display_name: Annotated[str, Form(max_length=200)] = "",
    role: Annotated[str, Form()] = "",
    password: Annotated[str, Form(max_length=1024)] = "",
    email: Annotated[str, Form(max_length=300)] = "",
) -> Response:
    svc = UserAdminService(db, actor, settings)
    try:
        svc.create(
            username=username, display_name=display_name, role=role, password=password, email=email
        )
    except ValidationFailed as e:
        db.rollback()
        return render_users(
            page,
            db,
            settings,
            actor,
            status_code=400,
            errors=e.errors,
            form={"username": username, "display_name": display_name, "role": role, "email": email},
            open_create=True,
        )
    return redirect("/admin/users", flash=("success", "admin.users.created"))


@web.get("/users/{user_id}")
def user_edit_page(
    user_id: str, page: PageDep, db: DbSession, settings: SettingsDep, actor: AdminActor
) -> Response:
    try:
        svc = UserAdminService(db, actor, settings)
        row = svc.get(user_id)
    except LookupError as e:
        raise HTTPException(404) from e
    return page.render(
        "core/admin/user_edit.html",
        row=row,
        roles=svc.roles(),
        errors={},
        tab="users",
        session_count=svc.session_count(user_id),
        powers_editable=_powers_editable(actor, row),
    )


def _powers_editable(actor: Actor, row: Any) -> bool:
    """The super-administrator may give a coach-tier person the administrator's powers."""
    return (
        actor.is_superadmin
        and row.role == Role.COACH
        and not row.user.is_superadmin
        and row.user.id != actor.user_id
        and row.user.deleted_at is None
    )


@web.post("/users/{user_id}")
def user_update(
    user_id: str,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    actor: AdminActor,
    tasks: BackgroundTasks,
    display_name: Annotated[str, Form(max_length=200)] = "",
    role: Annotated[str, Form()] = "",
    is_active: Annotated[bool, Form()] = False,
    email: Annotated[str, Form(max_length=300)] = "",
    email_field: Annotated[str, Form(max_length=1)] = "",
) -> Response:
    svc = UserAdminService(db, actor, settings)
    try:
        # The address is checked first and saved in the same commit as the rest: a
        # mistyped address changes nothing. A form without the address field (the page
        # marks it with "email_field") keeps the address; an empty field removes it.
        old = svc.set_email(user_id, email, commit=False) if email_field else None
        svc.update(user_id, display_name=display_name, role=role, is_active=is_active)
        _tell_old_address(db, settings, tasks, svc, user_id, old)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        return page.render(
            "core/admin/user_edit.html",
            status_code=400,
            row=svc.get(user_id),
            roles=svc.roles(),
            errors=e.errors,
            tab="users",
            session_count=svc.session_count(user_id),
        )
    return redirect("/admin/users", flash=("success", "common.saved"))


def _tell_old_address(
    db: Session,
    settings: Settings,
    tasks: BackgroundTasks,
    svc: UserAdminService,
    user_id: str,
    old: str | None,
) -> None:
    """The account's address changed: tell the previous one, when mail is set up."""
    if not old:
        return
    from app.core.auth.reset import PasswordResetService, email_changed_letter, send_letters

    if PasswordResetService(db, settings).available():
        user = svc.get(user_id).user
        letter = email_changed_letter(db, settings, user, old, svc.club_id)
        tasks.add_task(send_letters, [letter], settings)


@web.post("/users/{user_id}/password")
def user_reset_password(
    user_id: str,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    actor: AdminActor,
    password: Annotated[str, Form(max_length=1024)] = "",
) -> Response:
    svc = UserAdminService(db, actor, settings)
    try:
        svc.reset_password(user_id, password)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        return page.render(
            "core/admin/user_edit.html",
            status_code=400,
            row=svc.get(user_id),
            roles=svc.roles(),
            errors=e.errors,
            tab="users",
            session_count=svc.session_count(user_id),
        )
    return redirect(f"/admin/users/{user_id}", flash=("success", "admin.users.password_reset"))


@web.post("/users/{user_id}/sessions/revoke")
def user_revoke_sessions(
    user_id: str, db: DbSession, settings: SettingsDep, actor: AdminActor
) -> Response:
    try:
        UserAdminService(db, actor, settings).revoke_sessions(user_id)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        return redirect(
            f"/admin/users/{user_id}", flash=("error", e.errors.get("_", "common.error"))
        )
    return redirect(f"/admin/users/{user_id}", flash=("success", "admin.users.sessions_revoked"))


@web.post("/users/{user_id}/delete")
def user_delete(
    user_id: str, page: PageDep, db: DbSession, settings: SettingsDep, actor: AdminActor
) -> Response:
    try:
        UserAdminService(db, actor, settings).soft_delete(user_id)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        return redirect("/admin/users", flash=("error", e.errors.get("_", "common.error")))
    return redirect("/admin/users", flash=("success", "common.deleted"))


@web.post("/users/{user_id}/restore")
def user_restore(user_id: str, db: DbSession, settings: SettingsDep, actor: AdminActor) -> Response:
    try:
        UserAdminService(db, actor, settings).restore(user_id)
    except LookupError as e:
        raise HTTPException(404) from e
    return redirect("/admin/users", flash=("success", "common.restored"))


# ---- web: permissions -------------------------------------------------------------------


@web.get("/permissions")
def permissions_page(page: PageDep, db: DbSession, actor: AdminActor) -> Response:
    svc = PermissionMatrixService(db, actor)
    rows = svc.rows()
    keys = [r.resource.key for r in rows]
    roles = RoleRightsService(db, actor)
    coaches = svc.coaches()
    return page.render(
        "core/admin/permissions.html",
        rows=rows,
        roles=list(COACH_CLUB_ROLES),
        role_levels={role: roles.role_levels(role, keys) for role in COACH_CLUB_ROLES},
        coaches=coaches,
        rights=svc.rights(coaches),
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
) -> Response:
    """One cell of the matrix, after a change. ``marked``: the person's own level, or the
    club's change of the role's default."""
    res = resources.get(resource)
    return page.render(  # type: ignore[no-any-return]
        "core/admin/_level_select.html",
        user_id=user_id,
        role=role,
        resource=resource,
        level=level,
        marked=marked,
        levels=res.level_values if res else [],
        level_labels=dict(res.level_labels) if res else {},
    )


def _cell_error(page: Any, e: ValidationFailed) -> Response:
    return page.toast(  # type: ignore[no-any-return]
        Response(status_code=422), next(iter(e.errors.values())), level="error"
    )


@web.post("/permissions")
def permissions_set(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    user_id: Annotated[str, Form()],
    resource: Annotated[str, Form()],
    level: Annotated[str, Form()],
) -> Response:
    """A person's own level for one resource."""
    try:
        lvl = PermissionMatrixService(db, actor).set_level(user_id, resource, level)
    except ValidationFailed as e:
        db.rollback()
        return _cell_error(page, e)
    cell = _cell(page, resource, lvl, user_id=user_id, marked=True)
    return page.toast(cell, "admin.permissions.saved")


@web.post("/permissions/clear")
def permissions_clear(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    user_id: Annotated[str, Form()],
    resource: Annotated[str, Form()],
) -> Response:
    """Drop a person's own level: the role's default applies again."""
    try:
        lvl = RoleRightsService(db, actor).clear_own_level(user_id, resource)
    except ValidationFailed as e:
        db.rollback()
        return _cell_error(page, e)
    cell = _cell(page, resource, lvl, user_id=user_id)
    return page.toast(cell, "admin.permissions.cleared")


@web.post("/permissions/reset")
def permissions_reset(
    db: DbSession, actor: AdminActor, user_id: Annotated[str, Form()] = ""
) -> Response:
    """All of a person's own levels go: the role's defaults apply."""
    try:
        RoleRightsService(db, actor).reset_person(user_id)
    except ValidationFailed as e:
        db.rollback()
        return redirect("/admin/permissions", flash=("error", next(iter(e.errors.values()))))
    return redirect("/admin/permissions", flash=("success", "admin.permissions.reset_done"))


@web.post("/permissions/roles")
def permissions_role_set(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    role: Annotated[str, Form()],
    resource: Annotated[str, Form()],
    level: Annotated[str, Form()],
) -> Response:
    """The role's default for one resource, for the whole club."""
    try:
        lvl = RoleRightsService(db, actor).set_role_level(role, resource, level)
    except ValidationFailed as e:
        db.rollback()
        return _cell_error(page, e)
    changed = lvl != built_in_level(ClubRole(role), resources.get(resource))
    cell = _cell(page, resource, lvl, role=role, marked=changed)
    return page.toast(cell, "admin.permissions.saved")


@web.post("/permissions/roles/reset")
def permissions_role_reset(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    role: Annotated[str, Form()],
    resource: Annotated[str, Form()],
) -> Response:
    """The role's built-in default again."""
    try:
        lvl = RoleRightsService(db, actor).reset_role_level(role, resource)
    except ValidationFailed as e:
        db.rollback()
        return _cell_error(page, e)
    cell = _cell(page, resource, lvl, role=role)
    return page.toast(cell, "admin.permissions.cleared")


# ---- web: modules -----------------------------------------------------------------------


@web.get("/modules")
def modules_page(page: PageDep, db: DbSession, actor: AdminActor) -> Response:
    return page.render(
        "core/admin/modules.html",
        modules=ModuleToggleService(db, actor).state(),
        roles=ModuleToggleService.ROLES,
        tab="modules",
    )


@web.post("/modules")
def modules_set(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    module: Annotated[str, Form()],
    role: Annotated[str, Form()],
    enabled: Annotated[bool, Form()] = False,
) -> Response:
    try:
        ModuleToggleService(db, actor).set(module, role, enabled)
    except ValidationFailed as e:
        raise HTTPException(422) from e
    return redirect("/admin/modules", flash=("success", "common.saved"), htmx=page.is_htmx)


# ---- web: audit -------------------------------------------------------------------------


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


@web.get("/audit")
def audit_page(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    entity_type: str | None = None,
    entity_id: str | None = None,
    action: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    p: int = Query(1, ge=1),
) -> Response:
    svc = AuditQueryService(db, actor, page.t.gettext)
    f = AuditFilter(
        entity_type=entity_type or None,
        entity_id=entity_id or None,
        action=action or None,
        date_from=_parse_date(date_from),
        date_to=_parse_date(date_to),
    )
    rows, total = svc.query(f, p)
    pages = max(1, -(-total // svc.PAGE_SIZE))
    return page.render(
        "core/admin/audit.html",
        rows=rows,
        total=total,
        page_no=p,
        pages=pages,
        f=f,
        entity_types=svc.entity_types(),
        view=AuditView(page.t, page.fmt_dt, page.fmt_date),
        actions=[
            "create",
            "update",
            "delete",
            "restore",
            "purge",
            "redact",
            "login",
            "login_failed",
            "login_locked",
            "logout",
            "password_change",
            "password_reset",
            "session_revoked",
            "permission_preset",
            "permission_reset",
            "approve",
            "reject",
            "propose",
            "withdraw",
            "export",
            "backup",
        ],
        tab="audit",
    )


# ---- API --------------------------------------------------------------------------------


class UserOut(BaseModel):
    id: str
    username: str
    display_name: str
    email: str | None = None
    role: str = Field(description="admin, head_coach, coach, assistant, parent or athlete")
    tier: str = Field(description="The role's access tier: admin, coach or athlete")
    is_active: bool
    is_superadmin: bool | None = Field(
        default=None, description="Present only for the super-administrator"
    )
    deleted: bool
    last_login_at: datetime | None
    appointed_by: str | None = Field(
        default=None, description="Who invited the person into the club (owner's decision Q2-6)"
    )
    appointed_by_name: str | None = None


class UserCreateIn(BaseModel):
    username: str = Field(max_length=64)
    display_name: str = Field(max_length=200)
    role: str
    password: str = Field(max_length=1024)
    email: str | None = Field(default=None, max_length=300)


class UserUpdateIn(BaseModel):
    display_name: str = Field(max_length=200)
    role: str | None = Field(
        default=None,
        description=(
            "The role, or the access tier as before the separate roles: a tier equal to "
            "the person's current tier keeps their role (a head coach sent `coach` stays "
            "a head coach). Left out: unchanged."
        ),
    )
    club_role: str | None = Field(
        default=None, description="The exact role; wins over `role` when both are sent"
    )
    is_active: bool
    # Left out: the address stays as it is. Empty or null: no address.
    email: str | None = Field(default=None, max_length=300)


class PasswordResetIn(BaseModel):
    password: str = Field(max_length=1024)


class GrantIn(BaseModel):
    user_id: str
    resource: str
    level: str


class ModuleToggleIn(BaseModel):
    module: str
    role: str = "*"
    enabled: bool


class AuditOut(BaseModel):
    id: str
    created_at: datetime
    actor_id: str | None
    actor_name: str | None
    action: str
    entity_type: str
    entity_id: str | None
    changes: dict[str, Any] | None
    summary: str | None


def _user_out(row: Any, actor: Actor) -> UserOut:
    u = row.user
    out = UserOut(
        id=u.id,
        username=u.username,
        display_name=u.display_name,
        email=u.email,
        role=row.club_role.value,
        tier=row.role.value,
        is_active=u.is_active,
        deleted=u.deleted_at is not None,
        last_login_at=u.last_login_at,
    )
    # The super-administrator is never shown to anyone else, not even as a flag.
    if actor.is_superadmin:
        out.is_superadmin = u.is_superadmin
    if row.appointed_by is not None:
        out.appointed_by = row.appointed_by.id
        out.appointed_by_name = row.appointed_by.display_name
    return out


def _unprocessable(e: ValidationFailed) -> HTTPException:
    return HTTPException(422, detail={"errors": e.errors})


@api.get("/users", response_model=list[UserOut], response_model_exclude_unset=True)
def api_users(
    db: DbSession, settings: SettingsDep, actor: AdminActor, include_deleted: bool = False
) -> list[UserOut]:
    return [
        _user_out(r, actor)
        for r in UserAdminService(db, actor, settings).list(include_deleted=include_deleted)
        if actor.is_superadmin or not r.user.is_superadmin
    ]


@api.post("/users", response_model=UserOut, status_code=201, response_model_exclude_unset=True)
def api_user_create(
    body: UserCreateIn, db: DbSession, settings: SettingsDep, actor: AdminActor
) -> UserOut:
    svc = UserAdminService(db, actor, settings)
    try:
        user = svc.create(**body.model_dump())
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return _user_out(svc.get(user.id), actor)


@api.patch("/users/{user_id}", response_model=UserOut, response_model_exclude_unset=True)
def api_user_update(
    user_id: str,
    body: UserUpdateIn,
    db: DbSession,
    settings: SettingsDep,
    actor: AdminActor,
    tasks: BackgroundTasks,
) -> UserOut:
    svc = UserAdminService(db, actor, settings)
    try:
        old = None
        if "email" in body.model_fields_set:
            old = svc.set_email(user_id, body.email, commit=False)
        row = svc.get(user_id)
        assert row.club_role is not None
        role = body.club_role
        if role is None:
            role = (
                row.club_role.value
                if body.role is None or body.role == row.role.value
                else body.role
            )
        svc.update(user_id, display_name=body.display_name, role=role, is_active=body.is_active)
        _tell_old_address(db, settings, tasks, svc, user_id, old)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return _user_out(svc.get(user_id), actor)


@api.post("/users/{user_id}/password", status_code=204)
def api_user_password(
    user_id: str, body: PasswordResetIn, db: DbSession, settings: SettingsDep, actor: AdminActor
) -> Response:
    try:
        UserAdminService(db, actor, settings).reset_password(user_id, body.password)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return Response(status_code=204)


@api.delete("/users/{user_id}", status_code=204)
def api_user_delete(
    user_id: str, db: DbSession, settings: SettingsDep, actor: AdminActor
) -> Response:
    try:
        UserAdminService(db, actor, settings).soft_delete(user_id)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return Response(status_code=204)


@api.post("/users/{user_id}/restore", status_code=204)
def api_user_restore(
    user_id: str, db: DbSession, settings: SettingsDep, actor: AdminActor
) -> Response:
    try:
        UserAdminService(db, actor, settings).restore(user_id)
    except LookupError as e:
        raise HTTPException(404) from e
    return Response(status_code=204)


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
def api_permission_set(body: GrantIn, db: DbSession, actor: AdminActor) -> Response:
    """Set a person's own level (it wins over the role's default)."""
    try:
        PermissionMatrixService(db, actor).set_level(body.user_id, body.resource, body.level)
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return Response(status_code=204)


@api.delete("/permissions/{user_id}/{resource}")
def api_permission_clear(
    user_id: str, resource: str, db: DbSession, actor: AdminActor
) -> dict[str, str]:
    """Drop a person's own level; returns the level they have now (the role's)."""
    try:
        level = RoleRightsService(db, actor).clear_own_level(user_id, resource)
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return {"level": level.value}


@api.post("/permissions/{user_id}/reset", status_code=204)
def api_permission_reset(user_id: str, db: DbSession, actor: AdminActor) -> Response:
    """Drop all of a person's own levels: their role's defaults apply."""
    try:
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
    role: str, body: RoleLevelIn, db: DbSession, actor: AdminActor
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
    role: str, resource: str, db: DbSession, actor: AdminActor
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
def api_permission_preset(body: PresetIn, db: DbSession, actor: AdminActor) -> dict[str, str]:
    """Deprecated (the roles replace the presets): replace all levels of one coach with a
    ready-made set, which become the person's own; returns the new levels."""
    try:
        levels = PermissionMatrixService(db, actor).apply_preset(body.user_id, body.preset)
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return {key: level.value for key, level in levels.items()}


@api.post("/users/{user_id}/revoke-sessions")
def api_user_revoke_sessions(
    user_id: str, db: DbSession, settings: SettingsDep, actor: AdminActor
) -> dict[str, int]:
    """Sign the user out on every device."""
    try:
        count = UserAdminService(db, actor, settings).revoke_sessions(user_id)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return {"revoked": count}


@api.get("/modules")
def api_modules(db: DbSession, actor: AdminActor) -> list[dict[str, Any]]:
    return ModuleToggleService(db, actor).state()


@api.put("/modules", status_code=204)
def api_module_set(body: ModuleToggleIn, db: DbSession, actor: AdminActor) -> Response:
    try:
        ModuleToggleService(db, actor).set(body.module, body.role, body.enabled)
    except ValidationFailed as e:
        raise _unprocessable(e) from e
    return Response(status_code=204)


@api.get("/audit", response_model=list[AuditOut])
def api_audit(
    db: DbSession,
    actor: AdminActor,
    entity_type: str | None = None,
    entity_id: str | None = None,
    action: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    page: int = Query(1, ge=1),
) -> list[AuditOut]:
    rows, _ = AuditQueryService(db, actor).query(
        AuditFilter(entity_type, entity_id, action, None, date_from, date_to), page
    )
    return [AuditOut.model_validate(r, from_attributes=True) for r in rows]


@api.get(
    "/audit/export",
    response_class=StreamingResponse,
    responses={
        200: {"content": {"text/csv": {}}, "description": "CSV, UTF-8 with BOM, ';' between cells"}
    },
)
def api_audit_export(
    db: DbSession,
    actor: AdminActor,
    entity_type: str | None = None,
    entity_id: str | None = None,
    action: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> StreamingResponse:
    """The change log as CSV (UTF-8 with BOM, ``;``): every entry the page shows for the
    same filters, newest first, at most 50 000 (header ``X-Audit-Export-Truncated``)."""
    f = AuditFilter(
        entity_type or None, entity_id or None, action or None, None, date_from, date_to
    )
    return audit_export.csv_response(db, actor, f)


# ---- administrators' rights (super-administrator only; owner's decision Q8) ---------------


@web.get("/admin-rights")
def admin_rights_page(page: PageDep, db: DbSession, actor: AdminActor) -> Response:
    return page.render(
        "core/admin/admin_rights.html",
        rights=ADMIN_RIGHTS,
        people=AdminRightsService(db, actor).people(),
        tab="admin_rights",
    )


def _right_cell(page: Any, user_id: str, key: str, level: Level, *, marked: bool) -> Response:
    return page.render(  # type: ignore[no-any-return]
        "core/admin/_admin_right_select.html",
        user_id=user_id,
        right=BY_KEY[key],
        level=level,
        marked=marked,
    )


@web.post("/admin-rights")
def admin_rights_set(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    user_id: Annotated[str, Form()],
    resource: Annotated[str, Form()],
    level: Annotated[str, Form()],
) -> Response:
    try:
        lvl = AdminRightsService(db, actor).set_level(user_id, resource, level)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        return _cell_error(page, e)
    return page.toast(_right_cell(page, user_id, resource, lvl, marked=True), "admin.rights.saved")


@web.post("/admin-rights/clear")
def admin_rights_clear(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    user_id: Annotated[str, Form()],
    resource: Annotated[str, Form()],
) -> Response:
    try:
        lvl = AdminRightsService(db, actor).clear(user_id, resource)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        return _cell_error(page, e)
    cell = _right_cell(page, user_id, resource, lvl, marked=False)
    return page.toast(cell, "admin.rights.cleared")


@web.post("/admin-rights/people/{user_id}")
def admin_rights_powers(
    user_id: str,
    db: DbSession,
    settings: SettingsDep,
    actor: AdminActor,
    enabled: Annotated[bool, Form()] = False,
) -> Response:
    """Give a coach-tier person the administrator's powers in the club, or take them."""
    try:
        AdminRightsService(db, actor, settings).set_admin_powers(user_id, enabled)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        return redirect(
            f"/admin/users/{user_id}", flash=("error", e.errors.get("_", "common.error"))
        )
    done = "admin.rights.powers.granted" if enabled else "admin.rights.powers.revoked"
    return redirect(f"/admin/users/{user_id}", flash=("success", done))


class AdminRightIn(BaseModel):
    user_id: str
    right: str
    level: str


class AdminPowersIn(BaseModel):
    enabled: bool


@api.get("/admin-rights")
def api_admin_rights(db: DbSession, actor: AdminActor) -> dict[str, Any]:
    """The administrators' rights in the club; the super-administrator's alone."""
    people = AdminRightsService(db, actor).people()
    return {
        "rights": [
            {"key": r.key, "default": r.default.value, "levels": [lv.value for lv in r.levels]}
            for r in ADMIN_RIGHTS
        ],
        "people": [
            {
                "id": p.user.id,
                "display_name": p.user.display_name,
                "role": p.club_role.value,
                "levels": {k: lv.value for k, lv in p.levels.items()},
                "own": sorted(p.own),
            }
            for p in people
        ],
    }


@api.put("/admin-rights")
def api_admin_right_set(body: AdminRightIn, db: DbSession, actor: AdminActor) -> dict[str, str]:
    try:
        lvl = AdminRightsService(db, actor).set_level(body.user_id, body.right, body.level)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return {"level": lvl.value}


@api.delete("/admin-rights/{user_id}/{right}")
def api_admin_right_clear(
    user_id: str, right: str, db: DbSession, actor: AdminActor
) -> dict[str, str]:
    try:
        lvl = AdminRightsService(db, actor).clear(user_id, right)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return {"level": lvl.value}


@api.put("/admin-rights/people/{user_id}", status_code=204)
def api_admin_powers(
    user_id: str, body: AdminPowersIn, db: DbSession, settings: SettingsDep, actor: AdminActor
) -> Response:
    try:
        AdminRightsService(db, actor, settings).set_admin_powers(user_id, body.enabled)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return Response(status_code=204)


# ---- backups (routes live in app/core/admin/backups.py) ---------------------------------

web.include_router(backups.web)
api.include_router(backups.api)

# ---- trash (routes live in app/core/admin/trash.py) -------------------------------------

web.include_router(trash.web)
api.include_router(trash.api)

# ---- club options (routes live in app/core/admin/options.py) ----------------------------

web.include_router(options.web)
api.include_router(options.api)


# ---- interface visibility (Settings -> Interface) -------------------------------


def _ui_state(db: DbSession, actor: AdminActor, user: str) -> dict[str, Any]:
    assert actor.club_id is not None
    coaches = PermissionMatrixService(db, actor).coaches()
    if user != ui.DEFAULT and user not in {c.id for c in coaches}:
        raise HTTPException(404)
    svc = ui.UiSettingsService(db, actor.club_id)
    defaults = svc.rows(ui.DEFAULT)
    overrides = svc.rows(user) if user != ui.DEFAULT else {}
    effective = ui.hidden_for(db, actor.club_id, None if user == ui.DEFAULT else user)
    sections = [
        {
            "module": s.module,
            "label_key": s.label_key,
            "elements": [
                {
                    "key": e.key,
                    "kind": e.key.split(":", 1)[0],  # nav, widget or ui (part of a page)
                    "label_key": e.label_key,
                    "parent": e.parent,
                    "default_visible": defaults.get(e.key, True),
                    "override": overrides.get(e.key),
                    "visible": e.key not in effective,
                }
                for e in s.elements
            ],
        }
        for s in ui.ui_sections(db, actor.club_id)
    ]
    return {"user": user, "coaches": coaches, "sections": sections}


@web.get("/interface")
def interface_page(
    page: PageDep, db: DbSession, actor: AdminActor, user: str = ui.DEFAULT
) -> Response:
    state = _ui_state(db, actor, user)
    state["target"] = state.pop("user")  # "user" is the signed-in user in the layout
    return page.render("core/admin/interface.html", tab="interface", **state)


@web.post("/interface")
def interface_set(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    element: Annotated[str, Form(max_length=120)],
    user: Annotated[str, Form(max_length=26)] = ui.DEFAULT,
    state: Annotated[str, Form(max_length=8)] = "",
    visible: Annotated[bool, Form()] = False,
) -> Response:
    _ui_state(db, actor, user)  # validates the user
    assert actor.club_id is not None
    value: bool | None = visible if user == ui.DEFAULT else {"show": True, "hide": False}.get(state)
    try:
        ui.UiSettingsService(db, actor.club_id).set(element, user, value)
    except KeyError as e:
        raise HTTPException(422) from e
    db.commit()
    target = "/admin/interface" + ("" if user == ui.DEFAULT else f"?user={user}")
    return redirect(target, flash=("success", "common.saved"), htmx=page.is_htmx)


@web.post("/interface/reset")
def interface_reset(
    db: DbSession, actor: AdminActor, user: Annotated[str, Form(max_length=26)]
) -> Response:
    _ui_state(db, actor, user)
    assert actor.club_id is not None
    ui.UiSettingsService(db, actor.club_id).reset_user(user)
    db.commit()
    return redirect(f"/admin/interface?user={user}", flash=("success", "common.saved"))


class UiSettingIn(BaseModel):
    element: str = Field(max_length=120)
    user_id: str = Field(default=ui.DEFAULT, max_length=26)
    # Club default: true/false. A coach: true/false overrides the default, null follows it.
    visible: bool | None = None


@api.get("/interface")
def api_interface(db: DbSession, actor: AdminActor, user: str = ui.DEFAULT) -> dict[str, Any]:
    state = _ui_state(db, actor, user)
    state["coaches"] = [{"id": c.id, "display_name": c.display_name} for c in state["coaches"]]
    return state


@api.put("/interface", status_code=204)
def api_interface_set(body: UiSettingIn, db: DbSession, actor: AdminActor) -> Response:
    _ui_state(db, actor, body.user_id)
    assert actor.club_id is not None
    visible = True if body.user_id == ui.DEFAULT and body.visible is None else body.visible
    try:
        ui.UiSettingsService(db, actor.club_id).set(body.element, body.user_id, visible)
    except KeyError as e:
        raise HTTPException(422, "unknown element") from e
    db.commit()
    return Response(status_code=204)
