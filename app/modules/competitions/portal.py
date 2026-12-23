"""The personal cabinet: tournaments the athlete is entered for and how the earlier ones
went."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.modules.athletes.extensions import PORTAL_RESULTS, PortalBrief, PortalCard
from app.modules.athletes.models import Athlete
from app.modules.competitions.models import Registration, RegistrationStatus, Result, Tournament
from app.modules.competitions.service import summarize

RECENT = 5
SOON = timedelta(days=30)  # a tournament this near is on the first page


def card(session: Session, club_id: str, athlete: Athlete, today: date) -> dict[str, Any] | None:
    entries = [
        r
        for r in session.scalars(
            select(Registration)
            .join(Tournament, Tournament.id == Registration.tournament_id)
            .where(
                Registration.club_id == club_id,
                Registration.athlete_id == athlete.id,
                Registration.deleted_at.is_(None),
                Registration.status != RegistrationStatus.WITHDRAWN.value,
                Tournament.deleted_at.is_(None),
            )
            .order_by(Tournament.starts_on)
        )
        if r.tournament.last_day >= today
    ]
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
    if not entries and not results:
        return None
    return {"entries": entries, "results": results[:RECENT], "summary": summarize(results)}


def brief(
    session: Session, ctx: ClubContext, athlete: Athlete, card: dict[str, Any], t: Translator
) -> list[PortalBrief]:
    """The nearest tournament the athlete is entered for."""
    last = ctx.today() + SOON
    tournament = next(
        (r.tournament for r in card["entries"] if r.tournament.starts_on <= last), None
    )
    if tournament is None:
        return []
    text = t.gettext(
        "competitions.portal.brief", name=tournament.name, date=f"{tournament.starts_on:%d.%m.%Y}"
    )
    return [PortalBrief(text, "accent")]


def out(card: dict[str, Any]) -> dict[str, Any]:
    return {
        "entries": [
            {
                "tournament": r.tournament.name,
                "starts_on": r.tournament.starts_on.isoformat(),
                "location": r.tournament.location,
                "weight_class": r.weight_class,
                "status": r.status,
            }
            for r in card["entries"]
        ],
        "medals": {k: getattr(card["summary"], k) for k in ("gold", "silver", "bronze")},
        "results": [
            {"event": r.event_name, "date": r.event_date.isoformat(), "place": r.place}
            for r in card["results"]
        ],
    }


CARD = PortalCard(
    key="competitions",
    label_key="competitions.portal.title",
    template="competitions/_portal.html",
    context=card,
    icon="trophy",
    order=50,
    section=PORTAL_RESULTS,
    brief=brief,
    out=out,
)
