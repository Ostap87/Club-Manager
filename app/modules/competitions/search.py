"""What the search of the top bar finds in this module (``app.core.search``).

"tournaments": tournaments by name, location or organiser, for users with
``tournament.read``; the coming ones first (the nearest first), then the past ones,
newest first, with a badge.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.rbac.service import PermissionService
from app.core.search import SearchEntity, SearchPage, SearchRow, matches, translator, words


def _tournaments(
    db: Session, ctx: ClubContext, perms: PermissionService, query: str, limit: int
) -> SearchPage:
    # Imported here: this file is read while the module registers itself.
    from app.modules.competitions.service import TournamentService

    t = translator()
    terms = words(query)
    today = ctx.today()
    svc = TournamentService(db, ctx, perms)
    every = [*svc.list(upcoming=True, today=today), *svc.list(upcoming=False, today=today)]
    hits = [x for x in every if matches(terms, x.name, x.location, x.organizer)]
    rows = []
    for x in hits[:limit]:
        last = x.ends_on or x.starts_on
        dates = f"{x.starts_on:%d.%m.%Y}"
        if x.ends_on and x.ends_on != x.starts_on:
            dates += f" \u2013 {x.ends_on:%d.%m.%Y}"
        rows.append(
            SearchRow(
                title=x.name,
                href=f"/tournaments/{x.id}",
                subtitle=f"{dates} · {x.location}" if x.location else dates,
                icon="trophy",
                badge=t.gettext("competitions.search.past") if last < today else "",
            )
        )
    return SearchPage(rows, len(hits))


SEARCH: list[SearchEntity] = [
    SearchEntity(
        key="tournaments",
        label_key="competitions.search.label",
        icon="trophy",
        search=_tournaments,
        permission="tournament.read",
        nav="nav:/tournaments",
        placeholder_key="competitions.search.placeholder",
        hint_key="competitions.search.hint",
        order=50,
    ),
]
