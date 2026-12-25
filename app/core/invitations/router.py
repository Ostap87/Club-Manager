"""Invitation routes: the administrator's side (Settings -> Users) and the public page
the invited person opens (``/invite/<token>``), plus the JSON API of both."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core import styles
from app.core.admin.router import render_users
from app.core.auth.confirm import check_confirmed, ensure_confirmed
from app.core.auth.deps import (
    AdminActor,
    AdminArea,
    Auth,
    DbSession,
    OptionalAuth,
    SettingsDep,
    client_ip,
    set_session_cookie,
)
from app.core.auth.devices import signed_in
from app.core.auth.service import AuthService
from app.core.auth.twofactor_router import pending_target
from app.core.config import Settings
from app.core.errors import ValidationFailed
from app.core.invitations.links import forget_link, invite_link, stash_link
from app.core.invitations.service import (
    InvitationGone,
    InvitationService,
    aware,
    option_values,
    state_of,
)
from app.core.models import Club, ClubRole, Invitation, Role
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/api/v1", tags=["invitations"])

# The token is in the address: keep it out of Referer headers and caches.
PRIVATE = {"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}


# ---- administrator: web -------------------------------------------------------------------


def _show_link(settings: Settings, inv: Invitation, token: str) -> Response:
    """Back to the users page, which shows the link (see ``links.stash_link``)."""
    response = redirect("/admin/users")
    stash_link(response, settings, inv, token)
    return response


def for_staff(role: str) -> bool:
    """Whether the invitation gives rights in the club: then the inviter confirms who
    they are (``app.core.auth.confirm``). Inviting parents and athletes asks nothing."""
    try:
        return ClubRole(role).tier != Role.ATHLETE
    except ValueError:
        return False  # refused by the service


async def _confirm_renewal(
    invitation_id: str, request: Request, db: DbSession, settings: SettingsDep, auth: Auth
) -> None:
    inv = db.get(Invitation, invitation_id)
    if inv is not None and inv.club_id == auth.session.club_id and inv.role != Role.ATHLETE.value:
        await check_confirmed(request, db, settings, auth)


@web.post("/admin/invitations", dependencies=[AdminArea])
async def invitation_create(
    request: Request,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    actor: AdminActor,
    auth: Auth,
) -> Response:
    form = await request.form()

    def text(name: str) -> str:
        value = form.get(name)
        return value if isinstance(value, str) else ""

    if for_staff(text("role")):
        await check_confirmed(request, db, settings, auth)
    values = {"display_name": text("display_name"), "role": text("role"), "preset": text("preset")}
    try:
        inv, token = InvitationService(db, settings).create(
            actor,
            role=values["role"],
            display_name=values["display_name"],
            preset=values["preset"],
            option_values=option_values(form),
        )
    except ValidationFailed as e:
        db.rollback()
        return render_users(
            page,
            db,
            settings,
            actor,
            status_code=400,
            invite_errors=e.errors,
            invite_form=values,
            open_invite=True,
        )
    return _show_link(settings, inv, token)


@web.post(
    "/admin/invitations/{invitation_id}/renew",
    dependencies=[AdminArea, Depends(_confirm_renewal)],
)
def invitation_renew(
    invitation_id: str, db: DbSession, settings: SettingsDep, actor: AdminActor
) -> Response:
    try:
        inv, token = InvitationService(db, settings).renew(actor, invitation_id)
    except LookupError as e:
        raise HTTPException(404) from e
    return _show_link(settings, inv, token)


@web.post("/admin/invitations/{invitation_id}/revoke", dependencies=[AdminArea])
def invitation_revoke(
    invitation_id: str, db: DbSession, settings: SettingsDep, actor: AdminActor
) -> Response:
    try:
        InvitationService(db, settings).revoke(actor, invitation_id)
    except LookupError as e:
        raise HTTPException(404) from e
    response = redirect("/admin/users", flash=("success", "invite.revoked"))
    forget_link(response)
    return response


# ---- the invited person: web --------------------------------------------------------------


def _gone(page: Any, state: str) -> Response:
    response: Response = page.render(
        "core/invite_gone.html", status_code=404 if state == "missing" else 410, state=state
    )
    response.headers.update(PRIVATE)
    return response


def _form(
    page: Any,
    db: Session,
    inv: Invitation,
    token: str,
    *,
    signed_in: bool = False,
    errors: dict[str, str] | None = None,
    values: dict[str, str] | None = None,
) -> Response:
    club = db.get(Club, inv.club_id)
    # Signed out, the page cannot know the club by itself: the invitation tells it.
    style = {} if signed_in else styles.for_club(db, inv.club_id)
    response: Response = page.render(
        "core/invite.html",
        status_code=400 if errors else 200,
        token=token,
        invitation=inv,
        details=InvitationService(db, page.settings).describe(inv),
        club_name=club.name if club else "",
        signed_in=signed_in,
        errors=errors or {},
        form=values or {"display_name": inv.display_name or "", "username": "", "email": ""},
        **style,
    )
    response.headers.update(PRIVATE)
    return response


@web.get("/invite/{token}")
def invite_page(
    token: str, page: PageDep, db: DbSession, settings: SettingsDep, auth: OptionalAuth
) -> Response:
    inv, state = InvitationService(db, settings).lookup(token)
    if inv is None or state != "pending":
        return _gone(page, state)
    return _form(page, db, inv, token, signed_in=auth is not None)


@web.post("/invite/{token}")
def invite_accept(
    token: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    auth: OptionalAuth,
    username: Annotated[str, Form(max_length=64)] = "",
    display_name: Annotated[str, Form(max_length=200)] = "",
    password: Annotated[str, Form(max_length=1024)] = "",
    password2: Annotated[str, Form(max_length=1024)] = "",
    email: Annotated[str, Form(max_length=300)] = "",
) -> Response:
    svc = InvitationService(db, settings)
    inv, state = svc.lookup(token)
    if inv is None or state != "pending":
        return _gone(page, state)
    if auth is not None:  # somebody else's session in this browser: sign out first
        return _form(page, db, inv, token, signed_in=True)
    values = {"display_name": display_name, "username": username, "email": email}
    if password != password2:
        return _form(
            page, db, inv, token, errors={"password2": "auth.password.mismatch"}, values=values
        )
    try:
        user, session_token = svc.accept(
            token,
            username=username,
            display_name=display_name,
            password=password,
            ip=client_ip(request),
            user_agent=request.headers.get("user-agent", ""),
            email=email,
        )
    except InvitationGone as e:
        return _gone(page, e.state)
    except ValidationFailed as e:
        return _form(page, db, inv, token, errors=e.errors, values=values)
    target = pending_target(AuthService(db, settings).resolve(session_token))
    response = redirect(target or svc.first_step(user) or "/", flash=("success", "invite.welcome"))
    set_session_cookie(response, session_token, settings)
    signed_in(request, response, db, settings, session_token)
    response.headers.update(PRIVATE)
    return response


# ---- API ------------------------------------------------------------------------------------


class InvitationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: str = Field(
        default="coach", description="admin, head_coach, coach, assistant or reception"
    )
    display_name: str = Field(default="", max_length=200)
    preset: str = Field(
        default="",
        description="Deprecated: the role says it. With role=coach, head/assistant give "
        "that role; viewer/none set the person's own levels",
    )
    options: dict[str, list[str]] = Field(
        default_factory=dict, description='What modules add, e.g. {"member_clubs": [ids]}'
    )


class InvitationOut(BaseModel):
    id: str
    role: str = Field(description="The role the person gets (head_coach, assistant...)")
    tier: str = Field(description="Its access tier: admin, coach or athlete")
    display_name: str | None
    preset: str | None
    options: dict[str, Any]
    state: str
    created_at: datetime
    expires_at: datetime


class InvitationCreatedOut(InvitationOut):
    """``token`` and ``url`` are returned once: only a hash of the token is stored."""

    token: str
    url: str


class InvitationInfoOut(BaseModel):
    club: str
    role: str
    tier: str
    display_name: str | None
    expires_at: datetime


class AcceptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(max_length=200)
    username: str = Field(max_length=64)
    display_name: str = Field(max_length=200)
    password: str = Field(max_length=1024)
    email: str | None = Field(default=None, max_length=300)


class AcceptedOut(BaseModel):
    user_id: str
    username: str
    display_name: str
    role: str
    tier: str
    next: str | None = Field(description="Where the web UI continues (2FA setup), if anywhere")
    first_step: str | None = Field(
        default=None, description="The page to begin with after that: the person's contacts"
    )


def _out(inv: Invitation) -> dict[str, Any]:
    return {
        "id": inv.id,
        "role": inv.invited_role.value,
        "tier": inv.role,
        "display_name": inv.display_name,
        "preset": inv.preset,
        "options": inv.options or {},
        "state": state_of(inv),
        "created_at": aware(inv.created_at),
        "expires_at": aware(inv.expires_at),
    }


def _created(request: Request, settings: Settings, inv: Invitation, token: str) -> JSONResponse:
    url, _local = invite_link(request, settings, token)
    body = InvitationCreatedOut(**_out(inv), token=token, url=url)
    return JSONResponse(body.model_dump(mode="json"), status_code=201, headers=PRIVATE)


@api.get("/admin/invitations", response_model=list[InvitationOut], dependencies=[AdminArea])
def api_invitations(db: DbSession, settings: SettingsDep, actor: AdminActor) -> list[InvitationOut]:
    """Invitations nobody has used yet (expired ones included)."""
    return [InvitationOut(**_out(i)) for i in InvitationService(db, settings).waiting(actor)]


@api.post(
    "/admin/invitations",
    response_model=InvitationCreatedOut,
    status_code=201,
    dependencies=[AdminArea],
)
def api_invitation_create(
    body: InvitationIn,
    request: Request,
    db: DbSession,
    settings: SettingsDep,
    actor: AdminActor,
    auth: Auth,
) -> Response:
    if for_staff(body.role):
        ensure_confirmed(auth)
    try:
        inv, token = InvitationService(db, settings).create(
            actor,
            role=body.role,
            display_name=body.display_name,
            preset=body.preset,
            option_values=body.options,
        )
    except ValidationFailed as e:
        db.rollback()
        raise HTTPException(422, detail={"errors": e.errors}) from e
    return _created(request, settings, inv, token)


@api.post(
    "/admin/invitations/{invitation_id}/renew",
    response_model=InvitationCreatedOut,
    status_code=201,
    responses={404: {}},
    dependencies=[AdminArea, Depends(_confirm_renewal)],
)
def api_invitation_renew(
    invitation_id: str, request: Request, db: DbSession, settings: SettingsDep, actor: AdminActor
) -> Response:
    """A new link for the same invitation; the previous link stops working."""
    try:
        inv, token = InvitationService(db, settings).renew(actor, invitation_id)
    except LookupError as e:
        raise HTTPException(404) from e
    return _created(request, settings, inv, token)


@api.delete(
    "/admin/invitations/{invitation_id}",
    status_code=204,
    responses={404: {}},
    dependencies=[AdminArea],
)
def api_invitation_revoke(
    invitation_id: str, db: DbSession, settings: SettingsDep, actor: AdminActor
) -> Response:
    try:
        InvitationService(db, settings).revoke(actor, invitation_id)
    except LookupError as e:
        raise HTTPException(404) from e
    return Response(status_code=204)


@api.get("/invitations/{token}", response_model=InvitationInfoOut, responses={404: {}, 410: {}})
def api_invitation_info(token: str, db: DbSession, settings: SettingsDep) -> Response:
    """What a link invites to. 404: no such link; 410: used, expired or cancelled."""
    inv, state = InvitationService(db, settings).lookup(token)
    if inv is None or state != "pending":
        raise HTTPException(404 if state == "missing" else 410, detail={"state": state})
    club = db.get(Club, inv.club_id)
    body = InvitationInfoOut(
        club=club.name if club else "",
        role=inv.invited_role.value,
        tier=inv.role,
        display_name=inv.display_name,
        expires_at=aware(inv.expires_at),
    )
    return JSONResponse(body.model_dump(mode="json"), headers=PRIVATE)


@api.post(
    "/invitations/accept",
    response_model=AcceptedOut,
    status_code=201,
    responses={404: {}, 409: {}, 410: {}, 422: {}},
)
def api_invitation_accept(
    body: AcceptIn, request: Request, db: DbSession, settings: SettingsDep, auth: OptionalAuth
) -> Response:
    """Create the account of an invitation and sign in (the session cookie is set).
    409 when the caller is already signed in: sign out first."""
    if auth is not None:
        raise HTTPException(409, detail={"error": "signed_in"})
    svc = InvitationService(db, settings)
    try:
        user, session_token = svc.accept(
            body.token,
            username=body.username,
            display_name=body.display_name,
            password=body.password,
            ip=client_ip(request),
            user_agent=request.headers.get("user-agent", ""),
            email=body.email,
        )
    except InvitationGone as e:
        raise HTTPException(404 if e.state == "missing" else 410, detail={"state": e.state}) from e
    except ValidationFailed as e:
        raise HTTPException(422, detail={"errors": e.errors}) from e
    resolved = AuthService(db, settings).resolve(session_token)
    membership = user.memberships[0] if user.memberships else None
    out = AcceptedOut(
        user_id=user.id,
        username=user.username,
        display_name=user.display_name,
        role=membership.club_role_enum.value if membership else "",
        tier=membership.role if membership else "",
        next=pending_target(resolved),
        first_step=svc.first_step(user) or None,
    )
    response = JSONResponse(out.model_dump(mode="json"), status_code=201, headers=PRIVATE)
    set_session_cookie(response, session_token, settings)
    signed_in(request, response, db, settings, session_token)
    return response
