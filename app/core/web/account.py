"""The page of personal settings ("my settings"): the user's own theme, hints and tours.

``GET /account/settings`` shows, to every role (also to an account of an athlete), the
tab of the look and the hints: the theme (light, dark or "auto", kept with the account through
``app.core.personal``), the switch of the hints (``app.core.hints``) and, for the staff,
the automatic start of the guided tours and the button that shows them all again. Every
control saves at once: ``POST /account/settings`` takes one of ``theme=``, ``hints=`` or
``tours=`` and answers with a toast. The password and the two-step sign-in stay on their
own pages, the second tab (password and security).

The staff also choose their interface style there (``app.core.styles``): a plain form
``POST /account/settings/style`` with ``style=club`` (as the club) or a style's key. It
answers with a full reload, so the page is drawn in the new style at once.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Form, HTTPException
from fastapi.responses import HTMLResponse, Response

from app.core import hints, personal, styles, tours
from app.core.auth.deps import ActorDep, DbSession
from app.core.context import Actor
from app.core.models import Role
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect

web = APIRouter(include_in_schema=False)

_SWITCH = {"1": True, "0": False}


# No #fragment: a browser skips autofocus when the URL points at another element.
STYLE_PAGE = "/account/settings?focus=style"


def _render(page: Page, actor: Actor, *, style_error: str = "") -> HTMLResponse:
    extra: dict[str, Any] = {}
    if actor.role != Role.ATHLETE:
        club = styles.club_style(page.db, actor.club_id)
        extra = {
            "style_entries": styles.chooser(page.t.gettext, club=club),
            "style_checked": styles.personal_style(page.db, actor) or styles.AS_CLUB,
            "style_focus": bool(style_error) or page.request.query_params.get("focus") == "style",
            "style_error": style_error,
        }
    # A refused value sent through htmx: the style form alone, with the reason.
    template = "core/_account_style.html" if style_error and page.is_htmx else None
    return page.render(
        template or "core/account_settings.html",
        status_code=422 if style_error else 200,
        **extra,
    )


@web.get("/account/settings", response_class=HTMLResponse)
def settings_page(page: PageDep, actor: ActorDep) -> HTMLResponse:
    return _render(page, actor)


@web.post("/account/settings/style")
def save_style(
    page: PageDep,
    db: DbSession,
    actor: ActorDep,
    # No max_length: anything that is not a style's key is refused alike, with a 422.
    style: Annotated[str, Form()] = "",
) -> Response:
    """The user's own interface style; ``club`` forgets it. Athletes have no choice
    (404). After saving the whole page is loaded again, in the new style."""
    if actor.role == Role.ATHLETE or not actor.user_id or actor.club_id is None:
        raise HTTPException(404)  # no choice of one's own, or nowhere to keep it
    if style != styles.AS_CLUB and not styles.is_offered(style):
        return _render(page, actor, style_error=page.t.gettext("admin.options.error.choice"))
    styles.set_personal(db, actor, None if style == styles.AS_CLUB else style)
    db.commit()
    return redirect(STYLE_PAGE, flash=("success", "style.saved"), htmx=page.is_htmx)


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
