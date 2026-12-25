"""Guided tours: what the user has seen. The automatic start is switched on the page of
personal settings (app/core/web/account.py)."""

from __future__ import annotations

from typing import Annotated

from fastapi import Form
from fastapi.responses import Response

from app.core import tours
from app.core.auth.deps import ActorDep, DbSession, safe_next
from app.core.web.release import APIRouter
from app.core.web.templating import redirect

web = APIRouter(include_in_schema=False)


@web.post("/tours/seen")
def tour_seen(
    db: DbSession, actor: ActorDep, key: Annotated[str, Form(max_length=64)] = ""
) -> Response:
    """Called by the page when a tour starts by itself, so it does not start again."""
    if not tours.mark_seen(db, actor, key):
        return Response(status_code=404)
    db.commit()
    return Response(status_code=204)


@web.post("/tours/reset")
def tour_reset(
    db: DbSession, actor: ActorDep, next: Annotated[str, Form(max_length=2000)] = "/"
) -> Response:
    """Forget what was seen: every tour starts again on its page."""
    tours.reset(db, actor)
    db.commit()
    return redirect(safe_next(next), flash=("success", "help.flash.reset"))
