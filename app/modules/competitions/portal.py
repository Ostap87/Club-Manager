"""The personal cabinet: the coming tournaments, and how the earlier ones went."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.modules.athletes.extensions import PORTAL_RESULTS, PortalBrief, PortalCard
from app.modules.athletes.models import Athlete
from app.modules.competitions.cabinet import coming, elsewhere, other_clubs
from app.modules.competitions.models import Result
from app.modules.competitions.requests import NOTE_MAX
from app.modules.competitions.service import summarize

RECENT = 5
SOON = timedelta(days=30)  # a tournament this near is on the first page
OPEN_ROWS = 3  # tournaments on the card besides those the athlete is entered for


def coming_card(
    session: Session, club_id: str, athlete: Athlete, today: date
) -> dict[str, Any] | None:
    """Without the followed clubs: a card does not know who looks at it. The page "all
    tournaments" shows them."""
    rows = coming(session, club_id, athlete, today)
    others = bool(other_clubs(session, club_id, athlete))
    asked = elsewhere(session, club_id, athlete, today, rows)
    if not rows and not others and not asked:
        return None
    entered = [r for r in rows if r.entered]
    waiting = [r for r in rows if r.asked]
    rest = [r for r in rows if not r.entered and not r.asked]
    return {
        "athlete": athlete,
        "rows": [*entered, *waiting, *rest[:OPEN_ROWS]],
        "elsewhere": asked,
        "note_max": NOTE_MAX,
        "today": today,
        "others": others,
    }


def results_card(
    session: Session, club_id: str, athlete: Athlete, _today: date
) -> dict[str, Any] | None:
    results = list(
        session.scalars(
            select(Result)
            .where(
                Result.club_id == club_id,
                Result.athlete_id == athlete.id,
                Result.deleted_at.is_(None),
            )
            .order_by(Result.event_date.desc(), Result.created_at.desc())
        )
    )
    if not results:
        return None
    return {"results": results[:RECENT], "summary": summarize(results)}


def brief(
    session: Session, ctx: ClubContext, athlete: Athlete, card: dict[str, Any], t: Translator
) -> list[PortalBrief]:
    """The nearest tournament the athlete is entered for."""
    last = ctx.today() + SOON
    tournament = next(
        (r.tournament for r in card["rows"] if r.entered and r.tournament.starts_on <= last), None
    )
    if tournament is None:
        return []
    text = t.gettext(
        "competitions.portal.brief", name=tournament.name, date=f"{tournament.starts_on:%d.%m.%Y}"
    )
    return [PortalBrief(text, "accent")]


def coming_out(card: dict[str, Any]) -> dict[str, Any]:
    return {
        "tournaments": [
            {
                "tournament": r.tournament.name,
                "starts_on": r.tournament.starts_on.isoformat(),
                "location": r.tournament.location,
                "entries": [
                    {"weight_class": e.weight_class, "status": e.status} for e in r.entries
                ],
                "request": r.request.status if r.asked else None,
            }
            for r in card["rows"]
        ]
    }


def results_out(card: dict[str, Any]) -> dict[str, Any]:
    return {
        "medals": {k: getattr(card["summary"], k) for k in ("gold", "silver", "bronze")},
        "results": [
            {"event": r.event_name, "date": r.event_date.isoformat(), "place": r.place}
            for r in card["results"]
        ],
    }


CARDS = [
    PortalCard(
        key="tournaments",
        label_key="competitions.portal.upcoming",
        template="competitions/_portal_coming.html",
        context=coming_card,
        icon="calendar",
        order=48,
        section=PORTAL_RESULTS,
        brief=brief,
        out=coming_out,
    ),
    PortalCard(
        key="competitions",
        label_key="competitions.portal.title",
        template="competitions/_portal.html",
        context=results_card,
        icon="trophy",
        order=50,
        section=PORTAL_RESULTS,
        out=results_out,
    ),
]
