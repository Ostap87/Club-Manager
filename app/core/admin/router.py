"""Admin area: users and administrators' rights (web + API); the other settings pages
live in their own files and are mounted here, under the admin area's guard."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import BackgroundTasks, Form, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core import settings_nav
from app.core.admin import (
    audit,
    backup_encryption,
    backups,
    functions,
    interface,
    options,
    permissions,
    personal_data,
    trash,
)
from app.core.admin.accounts import accounts_page
from app.core.admin.common import _cell_error, _unprocessable
from app.core.admin.service import (
    AdminRightsService,
    UserAdminService,
    ValidationFailed,
)
from app.core.auth.confirm import Confirmed
from app.core.auth.deps import AdminActor, AdminArea, DbSession, SettingsDep
from app.core.auth.reset import EMAIL_CHANNEL, ResetLimitReached
from app.core.config import Settings
from app.core.context import Actor
from app.core.filters import multi_params
from app.core.invitations.links import stashed_link
from app.core.invitations.service import InvitationService
from app.core.models import ClubRole, Role
from app.core.modules.registry import actor_role_labels
from app.core.rbac.account_scope import is_protected, may_change_account
from app.core.rbac.admin_rights import ADMIN_RIGHTS, BY_KEY
from app.core.rbac.permissions import Level
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect

web = APIRouter(prefix="/admin", include_in_schema=False, dependencies=[AdminArea])
api = APIRouter(prefix="/api/v1/admin", tags=["admin"], dependencies=[AdminArea])


# ---- web: users -------------------------------------------------------------------------


@web.get("")
def admin_home(page: PageDep, db: DbSession, actor: AdminActor) -> Response:
    """The settings home page: every section with the pages this administrator may open."""
    groups = settings_nav.group(settings_nav.build(db, actor))
    return page.render("core/admin/index.html", home_groups=groups)


@web.get("/go")
def admin_go(db: DbSession, actor: AdminActor, to: str = "") -> Response:
    """The page select of a phone without scripts: to the page ``to`` names."""
    tab = settings_nav.find(settings_nav.build(db, actor), to)
    if tab is None:
        raise HTTPException(404)
    return redirect(tab.href)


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
    invites = InvitationService(db, settings)
    params = multi_params(page.request.query_params.multi_items())
    found = accounts_page(db, actor, settings, page.t, params, deleted=show_deleted)
    rows = found.rows
    roles = UserAdminService(db, actor, settings).roles()
    people = [
        Actor(
            row.user.id,
            row.user.display_name,
            actor.club_id,
            row.role,
            is_superadmin=row.user.is_superadmin,
            club_role=row.club_role,
        )
        for row in rows
    ]
    staff_options = [
        option
        for option in invites.options(actor.club_id)
        if {ClubRole(r).tier.value for r in roles} & set(option.roles)
    ]
    context: dict[str, Any] = {
        "rows": rows,
        "bar": found.bar,
        "pager": found.pager,
        "total": found.total,
        "only_invitations": found.only_invitations,
        "locked_accounts": {r.user.id for r in rows if not may_change_account(actor, r.user)},
        # How each person's role is named, as in their own user menu (``actor_role_labels``).
        "role_keys": dict(
            zip([p.user_id for p in people], actor_role_labels(db, people), strict=True)
        ),
        "show_deleted": show_deleted,
        "roles": roles,
        "errors": {},
        "form": {},
        "tab": "users",
        "invitations": found.invitations,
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
    _confirmed: Confirmed,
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
    return _user_page(page, UserAdminService(db, actor, settings), user_id)


def _user_page(
    page: Any,
    svc: UserAdminService,
    user_id: str,
    errors: dict[str, str] | None = None,
    role: str | None = None,
    typed: dict[str, str] | None = None,
) -> Response:
    """``role`` and ``typed`` (name and address): what was chosen and typed in a form that
    comes back with errors."""
    try:
        row = svc.get(user_id)
    except LookupError as e:
        raise HTTPException(404) from e
    assert row.club_role is not None
    return page.render(  # type: ignore[no-any-return]
        "core/admin/user_edit.html",
        status_code=400 if errors else 200,
        row=row,
        roles=svc.roles(),
        chosen_role=role if role in svc.roles() else row.club_role.value,
        typed=typed or {},
        errors=errors or {},
        tab="users",
        asks_address=svc.actor.is_superadmin and not is_protected(row.user),
        session_count=svc.session_count(user_id),
        powers_editable=_powers_editable(svc.actor, row),
        account_locked=not may_change_account(svc.actor, row.user, own=True),
        reset_route=svc.reset_link_route(user_id),
    )


def _granted(svc: UserAdminService, user_id: str) -> tuple[str, str]:
    """The person got the administrator's powers and their old password stopped working:
    send the link to set a new one. The message says when a temporary password is needed."""
    try:
        sent = bool(svc.send_reset_link(user_id).sent)
    except (ValidationFailed, ResetLimitReached):
        sent = False
    if sent:
        return "success", "admin.users.new_admin.sent"
    return "warning", "admin.users.new_admin.not_sent"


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
    _confirmed: Confirmed,
    display_name: Annotated[str, Form(max_length=200)] = "",
    role: Annotated[str, Form()] = "",
    is_active: Annotated[bool, Form()] = False,
    email: Annotated[str, Form(max_length=300)] = "",
    email_field: Annotated[str, Form(max_length=1)] = "",
    email_confirmed: Annotated[bool, Form()] = False,
) -> Response:
    svc = UserAdminService(db, actor, settings)
    try:
        # The address is checked first and saved in the same commit as the rest: a
        # mistyped address changes nothing. A form without the address field (the page
        # marks it with "email_field") keeps the address; an empty field removes it.
        old = svc.set_email(user_id, email, commit=False) if email_field else None
        svc.update(
            user_id,
            display_name=display_name,
            role=role,
            is_active=is_active,
            confirmed_email=email if email_confirmed else None,
        )
        _tell_addresses(db, settings, tasks, svc, user_id, old)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        typed = {"display_name": display_name} | ({"email": email} if email_field else {})
        return _user_page(page, svc, user_id, e.errors, role, typed)
    if svc.renewed:
        return redirect(f"/admin/users/{user_id}", flash=_granted(svc, user_id))
    if svc.sessions_ended:
        return redirect("/admin/users", flash=("success", "admin.users.address_sessions_ended"))
    return redirect("/admin/users", flash=("success", "common.saved"))


def _tell_addresses(
    db: Session,
    settings: Settings,
    tasks: BackgroundTasks,
    svc: UserAdminService,
    user_id: str,
    old: str | None,
) -> None:
    """The account's address changed: tell the previous one and the new one."""
    if not svc.address_changed:
        return
    from app.core.auth.reset import email_letters, send_letters

    letters = email_letters(db, settings, svc.get(user_id).user, old, svc.club_id)
    if letters:
        tasks.add_task(send_letters, letters, settings)


def _tell_restored(
    db: Session, settings: Settings, tasks: BackgroundTasks, svc: UserAdminService, user_id: str
) -> None:
    """A temporary password put the account's address back: both addresses are told."""
    from app.core.auth.reset import restored_letters, send_letters

    letters = restored_letters(db, settings, svc.get(user_id).user, svc.restored)
    if letters:
        tasks.add_task(send_letters, letters, settings)


@web.post("/users/{user_id}/password")
def user_reset_password(
    user_id: str,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    actor: AdminActor,
    tasks: BackgroundTasks,
    _confirmed: Confirmed,
    password: Annotated[str, Form(max_length=1024)] = "",
) -> Response:
    svc = UserAdminService(db, actor, settings)
    try:
        svc.reset_password(user_id, password)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        return _user_page(page, svc, user_id, e.errors)
    _tell_restored(db, settings, tasks, svc, user_id)
    if svc.restored is not None and svc.restored.any:
        # The page shows the address the account has now: the password goes to its owner.
        key = "admin.users.password_reset_ways_back"
        return redirect(f"/admin/users/{user_id}", flash=("warning", key))
    return redirect(f"/admin/users/{user_id}", flash=("success", "admin.users.password_reset"))


@web.post("/users/{user_id}/reset-link")
def user_send_reset_link(
    user_id: str, db: DbSession, settings: SettingsDep, actor: AdminActor
) -> Response:
    """Send the owner of the account a link to set a new password."""
    back = f"/admin/users/{user_id}"
    # One's own page has no temporary password to offer instead.
    own = "_own" if user_id == actor.user_id else ""
    try:
        result = UserAdminService(db, actor, settings).send_reset_link(user_id)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        return redirect(back, flash=("error", e.errors["_"]))
    except ResetLimitReached:
        return redirect(back, flash=("error", f"admin.users.reset_link.limit{own}"))
    if not result.sent:
        return redirect(back, flash=("error", f"admin.users.reset_link.failed{own}"))
    if EMAIL_CHANNEL in result.failed:
        return redirect(back, flash=("warning", "admin.users.reset_link.sent_no_mail"))
    if result.failed:
        return redirect(back, flash=("warning", "admin.users.reset_link.sent_mail_only"))
    return redirect(back, flash=("success", "admin.users.reset_link.sent"))


@web.post("/users/{user_id}/sessions/revoke")
def user_revoke_sessions(
    user_id: str, db: DbSession, settings: SettingsDep, actor: AdminActor, _confirmed: Confirmed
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
    user_id: str,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    actor: AdminActor,
    _confirmed: Confirmed,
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
def user_restore(
    user_id: str, db: DbSession, settings: SettingsDep, actor: AdminActor, _confirmed: Confirmed
) -> Response:
    try:
        UserAdminService(db, actor, settings).restore(user_id)
    except LookupError as e:
        raise HTTPException(404) from e
    return redirect("/admin/users", flash=("success", "common.restored"))


# ---- coaches' rights, modules, change log (routes in permissions.py, functions.py,
# audit.py) -------------------------------------------------------------------------

web.include_router(permissions.web)
web.include_router(functions.web)
web.include_router(audit.web)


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


CONFIRMED = (
    "Needed when the person gets the administrator's powers and has an address: the "
    "address, confirmed to be their own. Their old password, sessions and linked Telegram "
    "stop working; send a link (`/users/{id}/reset-link`) or set a temporary password."
)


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
    confirmed_email: str | None = Field(default=None, max_length=300, description=CONFIRMED)
    # Left out: the address stays as it is. Empty or null: no address.
    email: str | None = Field(default=None, max_length=300)


class PasswordResetIn(BaseModel):
    password: str = Field(max_length=1024)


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
    body: UserCreateIn,
    db: DbSession,
    settings: SettingsDep,
    actor: AdminActor,
    _confirmed: Confirmed,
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
    _confirmed: Confirmed,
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
        svc.update(
            user_id,
            display_name=body.display_name,
            role=role,
            is_active=body.is_active,
            confirmed_email=body.confirmed_email,
        )
        _tell_addresses(db, settings, tasks, svc, user_id, old)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return _user_out(svc.get(user_id), actor)


@api.post("/users/{user_id}/password", status_code=204)
def api_user_password(
    user_id: str,
    body: PasswordResetIn,
    db: DbSession,
    settings: SettingsDep,
    actor: AdminActor,
    tasks: BackgroundTasks,
    _confirmed: Confirmed,
) -> Response:
    svc = UserAdminService(db, actor, settings)
    try:
        svc.reset_password(user_id, body.password)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    _tell_restored(db, settings, tasks, svc, user_id)
    return Response(status_code=204)


class ResetLinkOut(BaseModel):
    sent: list[str] = Field(description='Where the link went: "email", "telegram"')
    failed: list[str] = Field(description="Channels that could not send it")


@api.post(
    "/users/{user_id}/reset-link",
    response_model=ResetLinkOut,
    responses={
        422: {"description": "The link cannot reach the account"},
        429: {"description": "Too many links in the last hour"},
        502: {"description": "No channel accepted the link"},
    },
)
def api_user_reset_link(
    user_id: str, db: DbSession, settings: SettingsDep, actor: AdminActor
) -> ResetLinkOut:
    """Send the owner of the account a single-use link to set a new password. The link
    itself is never returned."""
    try:
        result = UserAdminService(db, actor, settings).send_reset_link(user_id)
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        raise _unprocessable(e) from e
    except ResetLimitReached as e:
        raise HTTPException(429, detail="admin.users.reset_link.limit") from e
    if not result.sent:
        raise HTTPException(502, detail="admin.users.reset_link.failed")
    return ResetLinkOut(sent=result.sent, failed=result.failed)


@api.delete("/users/{user_id}", status_code=204)
def api_user_delete(
    user_id: str, db: DbSession, settings: SettingsDep, actor: AdminActor, _confirmed: Confirmed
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
    user_id: str, db: DbSession, settings: SettingsDep, actor: AdminActor, _confirmed: Confirmed
) -> Response:
    try:
        UserAdminService(db, actor, settings).restore(user_id)
    except LookupError as e:
        raise HTTPException(404) from e
    return Response(status_code=204)


api.include_router(permissions.api)


@api.post("/users/{user_id}/revoke-sessions")
def api_user_revoke_sessions(
    user_id: str, db: DbSession, settings: SettingsDep, actor: AdminActor, _confirmed: Confirmed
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


api.include_router(functions.api)


api.include_router(audit.api)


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
    _confirmed: Confirmed,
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
    _confirmed: Confirmed,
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
    _confirmed: Confirmed,
    enabled: Annotated[bool, Form()] = False,
    confirmed_email: Annotated[str, Form(max_length=300)] = "",
) -> Response:
    """Give a coach-tier person the administrator's powers in the club, or take them."""
    try:
        renewed = AdminRightsService(db, actor).set_admin_powers(
            settings, user_id, enabled, confirmed_email
        )
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        return redirect(f"/admin/users/{user_id}", flash=("error", next(iter(e.errors.values()))))
    if renewed:
        svc = UserAdminService(db, actor, settings)
        return redirect(f"/admin/users/{user_id}", flash=_granted(svc, user_id))
    done = "admin.rights.powers.granted" if enabled else "admin.rights.powers.revoked"
    return redirect(f"/admin/users/{user_id}", flash=("success", done))


class AdminRightIn(BaseModel):
    user_id: str
    right: str
    level: str


class AdminPowersIn(BaseModel):
    enabled: bool
    confirmed_email: str | None = Field(default=None, max_length=300, description=CONFIRMED)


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
def api_admin_right_set(
    body: AdminRightIn, db: DbSession, actor: AdminActor, _confirmed: Confirmed
) -> dict[str, str]:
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
    user_id: str, right: str, db: DbSession, actor: AdminActor, _confirmed: Confirmed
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
    user_id: str,
    body: AdminPowersIn,
    db: DbSession,
    settings: SettingsDep,
    actor: AdminActor,
    _confirmed: Confirmed,
) -> Response:
    try:
        AdminRightsService(db, actor).set_admin_powers(
            settings, user_id, body.enabled, body.confirmed_email
        )
    except LookupError as e:
        raise HTTPException(404) from e
    except ValidationFailed as e:
        db.rollback()
        raise _unprocessable(e) from e
    return Response(status_code=204)


# ---- backups (routes live in app/core/admin/backups.py) ---------------------------------

web.include_router(backups.web)
web.include_router(backup_encryption.web)
api.include_router(backups.api)
api.include_router(backup_encryption.api)

# ---- personal data: warnings and periods (app/core/admin/personal_data.py) ----------------

web.include_router(personal_data.web)
api.include_router(personal_data.api)

# ---- trash (routes live in app/core/admin/trash.py) -------------------------------------

web.include_router(trash.web)
api.include_router(trash.api)

# ---- club options (routes live in app/core/admin/options.py) ----------------------------

web.include_router(options.web)
api.include_router(options.api)


# ---- what coaches see (routes live in app/core/admin/interface.py) --------------------

web.include_router(interface.web)
api.include_router(interface.api)
