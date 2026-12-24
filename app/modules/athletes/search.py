"""What the search of the top bar finds in this module (``app.core.search``).

"athletes": every word of the query in the last name, first name, patronymic or nickname;
the phone (digits only) and the e-mail are matched only for a viewer who may read
contacts; a coach finds the athletes of the assigned clubs only. "clubs": the member
clubs by name, short name or city, never a deleted one; a coach finds the assigned ones.
Both need ``athlete.core.read`` and the section "nav:/athletes".
"""

from __future__ import annotations

from urllib.parse import quote

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.rbac.service import PermissionService
from app.core.search import SearchEntity, SearchPage, SearchRow, matches, translator, words

NAV = "nav:/athletes"
READ = "athlete.core.read"
CONTACTS_READ = "athlete.contacts.read"


def _contacts(perms: PermissionService) -> bool:
    return perms.can(CONTACTS_READ)


def _athletes(
    db: Session, ctx: ClubContext, perms: PermissionService, query: str, limit: int
) -> SearchPage:
    # Imported here: this file is read while the module registers itself.
    from app.modules.athletes.domain import age_on, format_phone
    from app.modules.athletes.models import Athlete, AthleteStatus
    from app.modules.athletes.queries import phone_digits, search
    from app.modules.athletes.service import AthleteRepository

    t = translator()
    contacts = _contacts(perms)
    repo = AthleteRepository(db, ctx)
    stmt = repo.query().where(search(query, contacts=contacts, births=True))
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    show_phone = contacts and phone_digits(query) is not None
    today = ctx.today()
    rows = []
    for a in repo.list(stmt.order_by(Athlete.sort_name, Athlete.id).limit(limit)):
        parts = [t.ngettext("athletes.years", age_on(a.birth_date, today))]
        club = a.live_club
        if club is not None:
            parts.append(club.label)
        if a.status != AthleteStatus.ACTIVE.value:
            parts.append(t.gettext(f"athletes.status.{a.status}"))
        if show_phone and a.phone:
            parts.append(format_phone(a.phone))
        version = f"{a.updated_at:%Y%m%d%H%M%S}" if a.updated_at else ""
        thumb = f"/athletes/{a.id}/photo?size=thumb&v={version}" if a.photo_thumb_key else None
        rows.append(
            SearchRow(
                title=f"{a.full_name} «{a.nickname}»" if a.nickname else a.full_name,
                href=f"/athletes/{a.id}",
                subtitle=" · ".join(parts),
                image=thumb,
                initials=a.initials,
            )
        )
    return SearchPage(rows, total, f"/athletes?q={quote(query)}&left=1")


def _clubs(
    db: Session, ctx: ClubContext, perms: PermissionService, query: str, limit: int
) -> SearchPage:
    from app.modules.athletes.models import Athlete, AthleteStatus
    from app.modules.athletes.queries import scoped
    from app.modules.athletes.service import MemberClubService

    t = translator()
    terms = words(query)
    svc = MemberClubService(db, ctx)
    clubs = list(svc.list())
    if not ctx.actor.is_admin:
        allowed = svc.coach_clubs(ctx.actor.user_id)
        clubs = [c for c in clubs if c.id in allowed]
    hits = [c for c in clubs if matches(terms, c.name, c.short_name, c.city)]
    shown = hits[:limit]
    counts: dict[str, int] = {}
    if shown:
        stmt = scoped(
            select(Athlete.member_club_id, func.count(Athlete.id))
            .where(
                Athlete.club_id == ctx.club_id,
                Athlete.deleted_at.is_(None),
                Athlete.status != AthleteStatus.LEFT.value,
                Athlete.member_club_id.in_([c.id for c in shown]),
            )
            .group_by(Athlete.member_club_id),
            ctx,
        )
        counts = {cid: int(n) for cid, n in db.execute(stmt).all() if cid}
    rows = []
    for c in shown:
        count = t.ngettext("athletes.search.clubs.count", counts.get(c.id, 0))
        rows.append(
            SearchRow(
                title=c.name,
                href=f"/athletes?club={c.id}",
                subtitle=f"{c.city} · {count}" if c.city else count,
                color=c.color,
                badge="" if c.is_active else t.gettext("athletes.search.inactive"),
            )
        )
    return SearchPage(rows, len(hits))


SEARCH: list[SearchEntity] = [
    SearchEntity(
        key="athletes",
        label_key="athletes.search.label",
        icon="users",
        search=_athletes,
        permission=READ,
        nav=NAV,
        placeholder_key=lambda p: (
            "athletes.search.placeholder.contacts"
            if _contacts(p)
            else "athletes.search.placeholder"
        ),
        hint_key=lambda p: (
            "athletes.search.hint.contacts" if _contacts(p) else "athletes.search.hint"
        ),
        empty_key="athletes.search.none",
        order=10,
    ),
    SearchEntity(
        key="clubs",
        label_key="athletes.search.clubs.label",
        icon="shield",
        search=_clubs,
        permission=READ,
        nav=NAV,
        placeholder_key="athletes.search.clubs.placeholder",
        hint_key="athletes.search.clubs.hint",
        order=20,
    ),
]
