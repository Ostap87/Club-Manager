"""The search of the top bar: the results of one entity.

``GET /search?scope=<key>&q=<text>`` answers with the fragment of results
(``core/_search_results.html``) of the entity ``scope`` (``app.core.search``): at most
eight rows, the count for screen readers, a link to the whole list where the entity has
one, a hint under the minimum of characters and "nothing found" with the other entities
on offer. On every request it checks the role, the module, the hidden sections and the
permission (``scopes_for``): an unknown scope or one the user is not offered answers 403
with no data, and so does every request of an account of an athlete (the path is not
among those open to that role, ``get_actor``).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Query
from fastapi.responses import Response

from app.core import search
from app.core.auth.deps import ClubCtx, DbSession, Perms
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep

web = APIRouter(include_in_schema=False)

RESULTS = "core/_search_results.html"


@web.get("/search")
def search_results(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    scope: Annotated[str, Query(max_length=40)] = "",
    q: Annotated[str, Query(max_length=search.MAX_QUERY)] = "",
) -> Response:
    scopes = search.scopes_for(db, ctx.actor, perms)
    entity = next((e for e in scopes if e.key == scope), None)
    if entity is None:
        return page.render(RESULTS, status_code=403, forbidden=True, search_scopes=scopes)
    q = q.strip()
    found = None
    if len(q) >= entity.min_chars:
        found = entity.search(db, ctx, perms, q, search.LIMIT)
    return page.render(
        RESULTS,
        forbidden=False,
        entity=entity,
        q=q,
        found=found,
        hint_key=entity.hint(perms),
        empty_key=entity.empty(perms),
        others=[e for e in scopes if e.key != entity.key],
        search_scopes=scopes,
    )
