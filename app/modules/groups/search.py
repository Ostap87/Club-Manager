"""What the search of the top bar finds in this module (``app.core.search``).

"groups": training groups by name, also the switched-off ones (with a badge), for users
with ``training.group.read``; a coach finds the groups that the list of groups shows to
that coach (the groups of the assigned clubs).
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.models import User
from app.core.rbac.service import PermissionService
from app.core.search import SearchEntity, SearchPage, SearchRow, matches, translator, words


def _groups(
    db: Session, ctx: ClubContext, perms: PermissionService, query: str, limit: int
) -> SearchPage:
    # Imported here: this file is read while the module registers itself.
    from app.modules.athletes.models import Discipline
    from app.modules.groups.service import GroupService

    t = translator()
    terms = words(query)
    svc = GroupService(db, ctx, perms)
    hits = [g for g in svc.groups(include_inactive=True) if matches(terms, g.name)]
    shown = hits[:limit]
    clubs = {c.id: c for c in svc.clubs()}
    discipline_ids = {g.discipline_id for g in shown if g.discipline_id}
    coach_ids = {g.coach_user_id for g in shown if g.coach_user_id}
    disciplines = (
        {d.id: d for d in db.scalars(select(Discipline).where(Discipline.id.in_(discipline_ids)))}
        if discipline_ids
        else {}
    )
    coaches = (
        {u.id: u for u in db.scalars(select(User).where(User.id.in_(coach_ids)))}
        if coach_ids
        else {}
    )
    rows = []
    for g in shown:
        club = clubs.get(g.member_club_id)
        discipline = disciplines.get(g.discipline_id or "")
        coach = coaches.get(g.coach_user_id or "")
        parts = [
            club.label if club else "",
            discipline.name if discipline else "",
            t.gettext("groups.search.coach", name=coach.display_name) if coach else "",
        ]
        rows.append(
            SearchRow(
                title=g.name,
                href=f"/schedule/groups/{g.id}",
                subtitle=" · ".join(p for p in parts if p),
                color=g.color,
                badge="" if g.is_active else t.gettext("groups.search.inactive"),
            )
        )
    return SearchPage(rows, len(hits))


SEARCH: list[SearchEntity] = [
    SearchEntity(
        key="groups",
        label_key="groups.search.label",
        icon="calendar",
        search=_groups,
        permission="training.group.read",
        nav="nav:/schedule",
        placeholder_key="groups.search.placeholder",
        hint_key="groups.search.hint",
        order=30,
    ),
]
