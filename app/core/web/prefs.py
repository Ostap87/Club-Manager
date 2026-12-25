"""Per-user interface preferences kept in cookies (no account data): the entries a user
pinned to the top of the menu."""

from __future__ import annotations

from typing import Annotated

from fastapi import Form, Request
from fastapi.responses import Response

from app.core.auth.deps import ActorDep, DbSession, Perms, SettingsDep, safe_next
from app.core.web.release import APIRouter
from app.core.web.templating import (
    MAX_NAV_PINS,
    NAV_PINS_COOKIE,
    nav_pins,
    pinnable_hrefs,
    redirect,
    visible_nav_items,
)

web = APIRouter(include_in_schema=False)

YEAR = 365 * 24 * 3600


@web.post("/nav/pin")
def nav_pin(
    request: Request,
    db: DbSession,
    actor: ActorDep,
    perms: Perms,
    settings: SettingsDep,
    href: Annotated[str, Form(max_length=64)] = "",
    next: Annotated[str, Form(max_length=2000)] = "/",
) -> Response:
    """Pin a menu entry to the top of the sidebar, or unpin it when it is pinned."""
    allowed = pinnable_hrefs(visible_nav_items(db, actor, perms))
    pins = [p for p in nav_pins(request) if p in allowed]
    flash = None
    if href in pins:
        pins.remove(href)
    elif href in allowed:
        if len(pins) >= MAX_NAV_PINS:
            flash = ("error", "nav.pin.limit")
        else:
            pins.append(href)
    response = redirect(safe_next(next), flash=flash)
    response.set_cookie(
        NAV_PINS_COOKIE,
        "|".join(pins),
        max_age=YEAR,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.secure_cookies,
    )
    return response
