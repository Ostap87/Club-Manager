"""What the competitions tell in the athlete's history (``athlete.timeline``): entries for
tournaments and results, each with the way to its tournament while the viewer can open it."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.modules.athletes.extensions import TimelineEntry, day_of, in_cabinet
from app.modules.athletes.models import Athlete
from app.modules.competitions.models import Registration, RegistrationStatus, Tournament
from app.modules.competitions.service import TOURNAMENT


def tournament_href(tournament: Tournament | None) -> str | None:
    """The page of a tournament, for the staff, while the tournament is kept."""
    if tournament is None or tournament.deleted_at is not None:
        return None
    return f"/tournaments/{tournament.id}"


def _entry_href(ctx: ClubContext, athlete: Athlete, tournament: Tournament) -> str | None:
    """In the cabinet: the list of the coming tournaments, where the athlete is entered."""
    if not in_cabinet(ctx):
        return tournament_href(tournament)
    if tournament.deleted_at is not None or tournament.last_day < ctx.today():
        return None
    return f"/my/tournaments?a={athlete.id}#tournament-{tournament.id}"


def registrations(
    session: Session, ctx: ClubContext, athlete: Athlete, t: Translator
) -> list[TimelineEntry]:
    """A line per tournament, however many disciplines the athlete is entered in; one more
    when every entry was withdrawn."""
    by_tournament: dict[str, list[Registration]] = {}
    for r in session.scalars(
        select(Registration)
        .where(
            Registration.club_id == ctx.club_id,
            Registration.athlete_id == athlete.id,
            Registration.deleted_at.is_(None),
        )
        .order_by(Registration.created_at.desc(), Registration.id.desc())
    ):
        by_tournament.setdefault(r.tournament_id, []).append(r)
    out = []
    for rows in by_tournament.values():
        tournament = rows[0].tournament
        name, day = tournament.name, f"{tournament.starts_on:%d.%m.%Y}"
        live = [r for r in rows if r.status != RegistrationStatus.WITHDRAWN.value]
        href = _entry_href(ctx, athlete, tournament)
        if not live:
            text = t.gettext("competitions.history.withdrawn", event=name)
            # The day itself is not kept: the last change, at the latest the tournament's end.
            on = min(max(day_of(ctx, r.updated_at) for r in rows), tournament.last_day)
            # The cabinet's list has the tournaments the athlete is entered for.
            link = None if in_cabinet(ctx) else href
            out.append(TimelineEntry(on, "entry_withdrawn", text, href=link, needs=TOURNAMENT))
            href = link
        # Entered in the program after the tournament: not later than the tournament.
        on = min(min(day_of(ctx, r.created_at) for r in rows), tournament.starts_on)
        text = t.gettext("competitions.history.entered", event=name, date=day)
        out.append(TimelineEntry(on, "entry", text, href=href, needs=TOURNAMENT))
    return out
