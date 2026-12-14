"""The personal cabinet: tournaments the athlete is entered for and how the earlier ones
went."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.athletes.extensions import PortalCard
from app.modules.athletes.models import Athlete
from app.modules.competitions.models import Registration, RegistrationStatus, Result, Tournament
from app.modules.competitions.service import summarize

RECENT = 5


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


CARD = PortalCard(
    key="competitions",
    label_key="competitions.portal.title",
    template="competitions/_portal.html",
    context=card,
    icon="trophy",
    order=50,
)
