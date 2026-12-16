"""The page of personal settings ("my settings"): the user's own theme, hints and tours.

``GET /account/settings`` shows, to every role (also to an account of an athlete), the
tab of the look and the hints: the theme (light, dark or "auto", kept with the account through
``app.core.personal``), the switch of the hints (``app.core.hints``) and, for the staff,
the automatic start of the guided tours and the button that shows them all again. Every
control saves at once: ``POST /account/settings`` takes one of ``theme=``, ``hints=`` or
``tours=`` and answers with a toast. The password and the two-step sign-in stay on their
own pages, the second tab (password and security).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Form
from fastapi.responses import HTMLResponse, Response

from app.core import hints, personal, tours
from app.core.auth.deps import ActorDep, DbSession
from app.core.models import Role
from app.core.web.templating import PageDep

web = APIRouter(include_in_schema=False)

_SWITCH = {"1": True, "0": False}


@web.get("/account/settings", response_class=HTMLResponse)
def settings_page(page: PageDep, actor: ActorDep) -> HTMLResponse:
    return page.render("core/account_settings.html")


@web.post("/account/settings")
def save_settings(
    page: PageDep,
    db: DbSession,
    actor: ActorDep,
    theme: Annotated[str | None, Form(max_length=8)] = None,
    hints_on: Annotated[list[str] | None, Form(alias="hints")] = None,
    tours_on: Annotated[list[str] | None, Form(alias="tours")] = None,
) -> Response:
    """Save one control of the page. A switch sends a hidden "0" and, when it is on, a
    "1" after it: the last value wins."""
    if theme is not None:
        if theme not in personal.THEMES:
            return Response(status_code=422)
        personal.set_theme(db, actor, theme)
    elif hints_on:
        if hints_on[-1] not in _SWITCH:
            return Response(status_code=422)
        hints.set_enabled(db, actor, _SWITCH[hints_on[-1]])
    elif tours_on:
        # The tours are written for the staff and start by themselves only where the
        # installation allows it.
        if actor.role == Role.ATHLETE or not page.settings.tours_auto:
            return Response(status_code=403)
        if tours_on[-1] not in _SWITCH:
            return Response(status_code=422)
        tours.set_auto(db, actor, _SWITCH[tours_on[-1]])
    else:
        return Response(status_code=422)
    db.commit()
    return page.toast(Response(status_code=204), "common.saved")
