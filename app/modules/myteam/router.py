"""The coach's page "Моя команда" (``/my-team``) and its API twin (``/api/v1/my-team``)."""

from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from app.core.auth.confirm import Confirmed
from app.core.auth.deps import ActorDep, DbSession, SettingsDep
from app.core.config import Settings
from app.core.errors import ValidationFailed
from app.core.invitations.links import forget_link, invite_link, stash_link, stashed_link
from app.core.invitations.service import state_of
from app.core.models import Invitation
from app.core.tenancy import NotFound
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.myteam.schemas import (
    AppointeeOut,
    LevelOut,
    RemovedOut,
    TeamInvitationOut,
    TeamInviteIn,
    TeamLevelIn,
    TeamLevelSetOut,
    TeamOut,
    WaitingOut,
)
from app.modules.myteam.service import PATH, Appointee, AppointService

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["my-team"])

LEVEL_FIELD = "level_"


def _service(db: Any, actor: Any, settings: Settings) -> AppointService:
    svc = AppointService(db, actor, settings)
    svc.require_read()
    return svc


def _person(svc: AppointService, user_id: str) -> Appointee:
    try:
        return svc.appointee(user_id)
    except LookupError:
        raise NotFound() from None


# ---- the page ---------------------------------------------------------------------------


def _team_page(
    page: Any,
    request: Request,
    svc: AppointService,
    settings: Settings,
    errors: dict[str, str] | None = None,
    values: dict[str, str] | None = None,
) -> Response:
    waiting = svc.waiting()
    link = stashed_link(request, svc.db, settings, svc.actor)
    if link is not None and link["invitation"].id not in {i.id for i in waiting}:
        link = None  # somebody else's invitation is not shown here
    roles = [r.value for r in svc.scope]
    return page.render(  # type: ignore[no-any-return]
        "myteam/team.html",
        status_code=422 if errors else 200,
        people=svc.appointees(),
        waiting=[(i, state_of(i), svc.can_handle(i)) for i in waiting],
        roles=roles,
        can_manage=svc.can_write,
        new_link=link,
        invite_hours=settings.invite_hours,
        errors=errors or {},
        v=values or {"role": roles[-1] if roles else "", "display_name": ""},
    )


@web.get(PATH)
def team_page(
    request: Request, page: PageDep, db: DbSession, actor: ActorDep, settings: SettingsDep
) -> Response:
    return _team_page(page, request, _service(db, actor, settings), settings)


@web.post(f"{PATH}/invite")
async def team_invite(
    request: Request,
    page: PageDep,
    db: DbSession,
    actor: ActorDep,
    settings: SettingsDep,
    _confirmed: Confirmed,
) -> Response:
    svc = _service(db, actor, settings)
    form = await request.form()
    values = {k: str(form.get(k) or "") for k in ("role", "display_name")}
    try:
        inv, token = svc.invite(values["role"], values["display_name"])
    except ValidationFailed as exc:
        db.rollback()
        return _team_page(page, request, svc, settings, exc.errors, values)
    response = redirect(PATH)
    stash_link(response, settings, inv, token, PATH)
    return response


def _own_invitation(svc: AppointService, invitation_id: str) -> None:
    if invitation_id not in {i.id for i in svc.waiting()}:
        raise NotFound()


@web.post(f"{PATH}/invitations/{{invitation_id}}/renew")
def team_invitation_renew(
    invitation_id: str, db: DbSession, actor: ActorDep, settings: SettingsDep, _confirmed: Confirmed
) -> Response:
    svc = _service(db, actor, settings)
    _own_invitation(svc, invitation_id)
    try:
        inv, token = svc.renew(invitation_id)
    except ValidationFailed as exc:
        db.rollback()
        return redirect(PATH, flash=("error", next(iter(exc.errors.values()))))
    response = redirect(PATH)
    stash_link(response, settings, inv, token, PATH)
    return response


@web.post(f"{PATH}/invitations/{{invitation_id}}/revoke")
def team_invitation_revoke(
    invitation_id: str, db: DbSession, actor: ActorDep, settings: SettingsDep
) -> Response:
    svc = _service(db, actor, settings)
    _own_invitation(svc, invitation_id)
    svc.revoke(invitation_id)
    response = redirect(PATH, flash=("success", "invite.revoked"))
    forget_link(response, PATH)
    return response


def _rights_page(
    page: Any,
    svc: AppointService,
    person: Appointee,
    errors: dict[str, str] | None = None,
) -> Response:
    return page.render(  # type: ignore[no-any-return]
        "myteam/rights.html",
        status_code=422 if errors else 200,
        person=person,
        rows=svc.levels(person),
        can_manage=svc.can_write,
        errors=errors or {},
    )


@web.get(f"{PATH}/{{user_id}}")
def team_person(
    user_id: str, page: PageDep, db: DbSession, actor: ActorDep, settings: SettingsDep
) -> Response:
    svc = _service(db, actor, settings)
    return _rights_page(page, svc, _person(svc, user_id))


@web.post(f"{PATH}/{{user_id}}/permissions")
async def team_person_levels(
    user_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    actor: ActorDep,
    settings: SettingsDep,
    _confirmed: Confirmed,
) -> Response:
    svc = _service(db, actor, settings)
    person = _person(svc, user_id)
    svc.require_write()
    form = await request.form()
    current = {row.resource.key: row.level.value for row in svc.levels(person)}
    errors: dict[str, str] = {}
    for name, value in form.multi_items():
        if not name.startswith(LEVEL_FIELD) or not isinstance(value, str):
            continue
        key = name[len(LEVEL_FIELD) :]
        if current.get(key) == value:
            continue
        try:
            svc.narrow(person.user.id, key, value, commit=False)
        except ValidationFailed as exc:
            errors[name] = next(iter(exc.errors.values()))
    if errors:
        db.rollback()
        return _rights_page(page, svc, _person(svc, user_id), errors)
    db.commit()
    return redirect(f"{PATH}/{person.user.id}", flash=("success", "myteam.flash.saved"))


@web.post(f"{PATH}/{{user_id}}/remove")
def team_person_remove(
    user_id: str, db: DbSession, actor: ActorDep, settings: SettingsDep, _confirmed: Confirmed
) -> Response:
    svc = _service(db, actor, settings)
    _person(svc, user_id)
    svc.remove(user_id)
    return redirect(PATH, flash=("success", "myteam.flash.removed"))


# ---- API ----------------------------------------------------------------------------------


def _appointee_out(p: Appointee) -> AppointeeOut:
    return AppointeeOut(
        id=p.user.id,
        display_name=p.user.display_name,
        username=p.user.username,
        role=p.role.value,
        is_active=p.user.is_active,
        manageable=p.manageable,
        narrowed=p.narrowed,
    )


def _waiting_out(inv: Invitation, can_manage: bool = True) -> WaitingOut:
    return WaitingOut(
        id=inv.id,
        role=inv.invited_role.value,
        display_name=inv.display_name,
        state=state_of(inv),
        expires_at=inv.expires_at,
        can_manage=can_manage,
    )


def _created(request: Request, settings: Settings, inv: Invitation, token: str) -> Response:
    url, local = invite_link(request, settings, token)
    out = TeamInvitationOut(**_waiting_out(inv).model_dump(), url=url, local_only=local)
    return JSONResponse(
        out.model_dump(mode="json"), status_code=201, headers={"Cache-Control": "no-store"}
    )


@api.get("/my-team", response_model=TeamOut)
def api_team(db: DbSession, actor: ActorDep, settings: SettingsDep) -> TeamOut:
    """The people the coach appointed and the invitations he issued (owner's decision
    Q2-6). Only for the coach tier; an administrator uses the users API."""
    svc = _service(db, actor, settings)
    return TeamOut(
        roles=[r.value for r in svc.scope],
        can_manage=svc.can_write,
        people=[_appointee_out(p) for p in svc.appointees()],
        invitations=[_waiting_out(i, svc.can_handle(i)) for i in svc.waiting()],
    )


@api.post("/my-team/invitations", response_model=TeamInvitationOut, status_code=201)
def api_team_invite(
    body: TeamInviteIn,
    request: Request,
    db: DbSession,
    actor: ActorDep,
    settings: SettingsDep,
    _confirmed: Confirmed,
) -> Response:
    """Invite a helper: a head coach invites a coach or an assistant, a coach an
    assistant. The link is in the answer and is not shown again."""
    svc = _service(db, actor, settings)
    inv, token = svc.invite(body.role, body.display_name or "")
    return _created(request, settings, inv, token)


@api.post(
    "/my-team/invitations/{invitation_id}/renew",
    response_model=TeamInvitationOut,
    status_code=201,
)
def api_team_invitation_renew(
    invitation_id: str,
    request: Request,
    db: DbSession,
    actor: ActorDep,
    settings: SettingsDep,
    _confirmed: Confirmed,
) -> Response:
    svc = _service(db, actor, settings)
    _own_invitation(svc, invitation_id)
    inv, token = svc.renew(invitation_id)
    return _created(request, settings, inv, token)


@api.delete("/my-team/invitations/{invitation_id}", status_code=204)
def api_team_invitation_revoke(
    invitation_id: str, db: DbSession, actor: ActorDep, settings: SettingsDep
) -> Response:
    svc = _service(db, actor, settings)
    _own_invitation(svc, invitation_id)
    svc.revoke(invitation_id)
    return Response(status_code=204)


@api.get("/my-team/{user_id}/permissions", response_model=list[LevelOut])
def api_team_levels(
    user_id: str, db: DbSession, actor: ActorDep, settings: SettingsDep
) -> list[LevelOut]:
    svc = _service(db, actor, settings)
    return [
        LevelOut(resource=r.resource.key, level=r.level.value, cap=r.cap.value, own=r.own)
        for r in svc.levels(_person(svc, user_id))
    ]


@api.put("/my-team/{user_id}/permissions", response_model=TeamLevelSetOut)
def api_team_level(
    user_id: str,
    body: TeamLevelIn,
    db: DbSession,
    actor: ActorDep,
    settings: SettingsDep,
    _confirmed: Confirmed,
) -> TeamLevelSetOut:
    """Narrow the person's level for a resource (or give back up to the cap: the role's
    default, never more than the coach has himself). A wider level: 403."""
    svc = _service(db, actor, settings)
    _person(svc, user_id)
    return TeamLevelSetOut(level=svc.narrow(user_id, body.resource, body.level).value)


@api.delete("/my-team/{user_id}", response_model=RemovedOut)
def api_team_remove(
    user_id: str, db: DbSession, actor: ActorDep, settings: SettingsDep, _confirmed: Confirmed
) -> RemovedOut:
    """Take the person out of the club: soft, the account is switched off and the
    administrator can switch it on again. Nothing is deleted."""
    svc = _service(db, actor, settings)
    _person(svc, user_id)
    user = svc.remove(user_id)
    return RemovedOut(id=user.id, is_active=user.is_active)
