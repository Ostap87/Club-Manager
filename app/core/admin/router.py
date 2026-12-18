"""Admin area: users, permission matrix, module toggles, audit log (web + API)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core import ui
from app.core.admin import backups, options, trash
from app.core.admin.audit_view import AuditView
from app.core.admin.service import (
    AuditFilter,
    AuditQueryService,
    ModuleToggleService,
    PermissionMatrixService,
    UserAdminService,
    ValidationFailed,
)
from app.core.auth.deps import AdminActor, DbSession, SettingsDep
from app.core.config import Settings
from app.core.context import Actor
from app.core.invitations.links import stashed_link
from app.core.invitations.service import InvitationService, state_of
from app.core.models import Role
from app.core.modules.registry import actor_role_label
from app.core.rbac.permissions import Level, resources
from app.core.rbac.presets import PRESETS, level_for
from app.core.web.templating import PageDep, redirect

web = APIRouter(prefix="/admin", include_in_schema=False)
api = APIRouter(prefix="/api/v1/admin", tags=["admin"])

ROLE_CHOICES = [Role.ADMIN.value, Role.COACH.value]
LEVELS = [lvl.value for lvl in Level]


# ---- web: users -------------------------------------------------------------------------


@web.get("")
def admin_home(actor: AdminActor) -> Response:
    return redirect("/admin/users")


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
                ),
            )
            for row in rows
        },
        "show_deleted": show_deleted,
        "roles": ROLE_CHOICES,
        "errors": {},
        "form": {},
        "tab": "users",
        "invitations": [
            (inv, state_of(inv), invites.describe(inv)) for inv in invites.waiting(actor)
        ],
        "invite_options": [
            (option, option.choices(db, actor.club_id))
            for option in invites.options(actor.club_id)
            if set(option.roles) & set(ROLE_CHOICES)  # the dialog invites staff
        ],
        "invite_presets": PRESETS,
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
        roles=ROLE_CHOICES,
        errors={},
        tab="users",
        session_count=svc.session_count(user_id),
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
            roles=ROLE_CHOICES,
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
            roles=ROLE_CHOICES,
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
    return page.render(
        "core/admin/permissions.html",
        rows=svc.rows(),
        coaches=svc.coaches(),
        grants=svc.grants(),
        levels=LEVELS,
        Level=Level,
        presets=PRESETS,
        tab="permissions",
    )


@web.post("/permissions/preset")
def permissions_preset(
    db: DbSession,
    actor: AdminActor,
    user_id: Annotated[str, Form()] = "",
    preset: Annotated[str, Form()] = "",
) -> Response:
    try:
        PermissionMatrixService(db, actor).apply_preset(user_id, preset)
    except ValidationFailed as e:
        db.rollback()
        return redirect("/admin/permissions", flash=("error", next(iter(e.errors.values()))))
    return redirect("/admin/permissions", flash=("success", "admin.presets.applied"))


@web.post("/permissions")
def permissions_set(
    page: PageDep,
    db: DbSession,
    actor: AdminActor,
    user_id: Annotated[str, Form()],
    resource: Annotated[str, Form()],
    level: Annotated[str, Form()],
) -> Response:
    try:
        lvl = PermissionMatrixService(db, actor).set_level(user_id, resource, level)
    except ValidationFailed as e:
        db.rollback()
        response = Response(status_code=422)
        return page.toast(response, next(iter(e.errors.values())), level="error")
    res = resources.get(resource)
    response = page.render(
        "core/admin/_level_select.html",
        user_id=user_id,
        resource=resource,
        level=lvl,
        levels=LEVELS,
        supports_propose=res.supports_propose if res else False,
        level_labels=dict(res.level_labels) if res else {},
    )
    return page.toast(response, "admin.permissions.saved")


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
    role: str
    is_active: bool
    is_superadmin: bool
    deleted: bool
    last_login_at: datetime | None


class UserCreateIn(BaseModel):
    username: str = Field(max_length=64)
    display_name: str = Field(max_length=200)
    role: str
    password: str = Field(max_length=1024)
    email: str | None = Field(default=None, max_length=300)


class UserUpdateIn(BaseModel):
    display_name: str = Field(max_length=200)
    role: str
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


def _user_out(row: Any) -> UserOut:
    u = row.user
    return UserOut(
        id=u.id,
        username=u.username,
        display_name=u.display_name,
        email=u.email,
        role=row.role.value,
        is_active=u.is_active,
        is_superadmin=u.is_superadmin,
        deleted=u.deleted_at is not None,
        last_login_at=u.last_login_at,
    )


def _unprocessable(e: ValidationFailed) -> HTTPException:
    return HTTPException(422, detail={"errors": e.errors})


@api.get("/users", response_model=list[UserOut])
def api_users(
    db: DbSession, settings: SettingsDep, actor: AdminActor, include_deleted: bool = False
) -> list[UserOut]:
    return [
        _user_out(r)
        for r in UserAdminService(db, actor, settings).list(include_deleted=include_deleted)
    ]


@api.post("/users", response_model=UserOut, status_code=201)
def api_user_create(
    body: UserCreateIn, db: DbSession, settings: SettingsDep, actor: AdminActor
) -> UserOut:
    svc = UserAdminService(db, actor, settings)
    try:
        user = svc.create(**body.model_dump())
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return _user_out(svc.get(user.id))


@api.patch("/users/{user_id}", response_model=UserOut)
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
        svc.update(user_id, **body.model_dump(exclude={"email"}))
        _tell_old_address(db, settings, tasks, svc, user_id, old)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return _user_out(svc.get(user_id))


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
    svc = PermissionMatrixService(db, actor)
    grants = svc.grants()
    return {
        "resources": [r.resource.key for r in svc.rows()],
        "coaches": [
            {
                "id": c.id,
                "display_name": c.display_name,
                "levels": {
                    r.resource.key: grants.get((c.id, r.resource.key), Level.NONE).value
                    for r in svc.rows()
                },
            }
            for c in svc.coaches()
        ],
    }


@api.put("/permissions", status_code=204)
def api_permission_set(body: GrantIn, db: DbSession, actor: AdminActor) -> Response:
    try:
        PermissionMatrixService(db, actor).set_level(body.user_id, body.resource, body.level)
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return Response(status_code=204)


class PresetIn(BaseModel):
    user_id: str
    preset: str = Field(max_length=32)


@api.get("/permissions/presets")
def api_permission_presets(db: DbSession, actor: AdminActor) -> list[dict[str, Any]]:
    """Ready-made sets and the level each gives for every resource of the matrix."""
    rows = PermissionMatrixService(db, actor).rows()
    return [
        {
            "key": p.key,
            "levels": {r.resource.key: level_for(p, r.resource).value for r in rows},
        }
        for p in PRESETS
    ]


@api.post("/permissions/preset")
def api_permission_preset(body: PresetIn, db: DbSession, actor: AdminActor) -> dict[str, str]:
    """Replace all levels of one coach with a ready-made set; returns the new levels."""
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
