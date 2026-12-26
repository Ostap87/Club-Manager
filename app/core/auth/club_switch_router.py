"""Routes of the club switcher (``app.core.auth.club_switch``): the menu's form
``POST /account/club`` and the API ``GET``/``POST /api/v1/account/club``."""

from __future__ import annotations

from typing import Annotated

from fastapi import Form
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.core.auth import club_switch
from app.core.auth.deps import ActorDep, Auth, DbSession
from app.core.rbac.service import PermissionDenied
from app.core.web.release import APIRouter
from app.core.web.templating import redirect

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/api/v1/account", tags=["account"])


class ClubSwitchIn(BaseModel):
    club_id: str = Field(min_length=1, max_length=26)


class ClubChoiceOut(BaseModel):
    id: str
    name: str
    current: bool


class ClubsOut(BaseModel):
    current: str
    clubs: list[ClubChoiceOut]


@web.post("/account/club")
def switch_club(
    db: DbSession,
    auth: Auth,
    actor: ActorDep,
    club_id: Annotated[str, Form(max_length=26)] = "",
) -> Response:
    """Rebind the session and go to the home page of the club entered."""
    club_switch.switch(db, auth, actor, club_id)
    response = redirect("/", flash=("success", "club_switch.done"))
    return club_switch.forget_club_cookies(response)


def _clubs(db: DbSession, auth: Auth) -> ClubsOut:
    clubs = club_switch.all_clubs(db)
    current = auth.session.club_id
    return ClubsOut(
        current=current,
        clubs=[ClubChoiceOut(id=c.id, name=c.name, current=c.id == current) for c in clubs],
    )


@api.get("/club", response_model=ClubsOut, responses={403: {}})
def api_clubs(db: DbSession, auth: Auth, actor: ActorDep) -> ClubsOut:
    """The clubs of the installation and the one of this session (super-administrator)."""
    if not actor.is_superadmin:
        raise PermissionDenied(club_switch.PERMISSION)
    return _clubs(db, auth)


@api.post("/club", response_model=ClubsOut, responses={403: {}, 404: {}})
def api_switch_club(body: ClubSwitchIn, db: DbSession, auth: Auth, actor: ActorDep) -> Response:
    """Rebind the session to another club (super-administrator); the answer lists the
    clubs with the new current one."""
    club_switch.switch(db, auth, actor, body.club_id)
    out = _clubs(db, auth)
    response = Response(out.model_dump_json(), media_type="application/json")
    return club_switch.forget_club_cookies(response)
