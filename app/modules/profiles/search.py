"""What the search of the top bar finds in this module (``app.core.search``).

"coaches": coaches by display name, for users with ``coach.read``; the same people as
the page of coaches shows to the viewer (the current coaches).
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.rbac.service import PermissionService
from app.core.search import SearchEntity, SearchPage, SearchRow, initials, matches, words


def _coaches(
    db: Session, ctx: ClubContext, perms: PermissionService, query: str, limit: int
) -> SearchPage:
    # Imported here: this file is read while the module registers itself.
    from app.modules.profiles.router import photo_url
    from app.modules.profiles.service import CoachService

    terms = words(query)
    hits = [
        c for c in CoachService(db, ctx).cards(ctx.today()) if matches(terms, c.user.display_name)
    ]
    rows = [
        SearchRow(
            title=c.user.display_name,
            href=f"/coaches/{c.user.id}",
            subtitle=" · ".join([*(m.label for m in c.clubs), *(d.name for d in c.disciplines)]),
            image=photo_url(c.user.id, c.profile, "thumb"),
            initials=initials(c.user.display_name),
        )
        for c in hits[:limit]
    ]
    return SearchPage(rows, len(hits), None)


SEARCH: list[SearchEntity] = [
    SearchEntity(
        key="coaches",
        label_key="profiles.search.label",
        icon="user",
        search=_coaches,
        permission="coach.read",
        nav="nav:/coaches",
        placeholder_key="profiles.search.placeholder",
        hint_key="profiles.search.hint",
        order=40,
    ),
]
