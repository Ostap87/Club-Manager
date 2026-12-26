"""«Мої фільтри» of a list: keep what is chosen now, or let a set go."""

from __future__ import annotations

from typing import Annotated

from fastapi import Form
from fastapi.responses import Response

from app.core import saved_filters
from app.core.auth.deps import ActorDep, DbSession
from app.core.web.release import APIRouter
from app.core.web.templating import redirect

web = APIRouter(include_in_schema=False)

Query = Annotated[str, Form(max_length=4000)]
Name = Annotated[str, Form(max_length=200)]


@web.post("/filters/{key}")
def save_set(
    key: str, db: DbSession, actor: ActorDep, name: Name = "", query: Query = ""
) -> Response:
    if key not in saved_filters.LISTS:
        return Response(status_code=404)
    done = saved_filters.save(db, actor, key, name, query)
    db.commit()
    full = not done and len(saved_filters.sets(db, actor, key)) >= saved_filters.MAX_SETS
    refused = "filter.saved.limit" if full else "filter.saved.refused"
    flash = ("success", "filter.saved.done") if done else ("error", refused)
    return redirect(saved_filters.address(key, query), flash=flash)


@web.post("/filters/{key}/remove")
def remove_set(
    key: str, db: DbSession, actor: ActorDep, name: Name = "", query: Query = ""
) -> Response:
    if key not in saved_filters.LISTS:
        return Response(status_code=404)
    saved_filters.remove(db, actor, key, name)
    db.commit()
    return redirect(saved_filters.address(key, query), flash=("success", "filter.saved.removed"))
