"""The personal cabinet: the athlete's belts, ranks and titles."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.athletes.extensions import PORTAL_RESULTS, PortalCard
from app.modules.athletes.models import Athlete
from app.modules.regalia.models import RankAward, Title
from app.modules.regalia.service import current_ranks


def card(session: Session, club_id: str, athlete: Athlete, today: date) -> dict[str, Any] | None:
    awards = list(
        session.scalars(
            select(RankAward).where(
                RankAward.club_id == club_id,
                RankAward.athlete_id == athlete.id,
                RankAward.deleted_at.is_(None),
            )
        )
    )
    titles = list(
        session.scalars(
            select(Title)
            .where(
                Title.club_id == club_id,
                Title.athlete_id == athlete.id,
                Title.deleted_at.is_(None),
            )
            .order_by(Title.awarded_on.desc().nulls_last(), Title.created_at.desc())
        )
    )
    if not awards and not titles:
        return None
    return {"current": current_ranks(awards), "titles": titles}


def out(card: dict[str, Any]) -> dict[str, Any]:
    return {
        "ranks": [
            {"name": c.rank.name, "stripes": c.stripes, "since": c.since.isoformat()}
            for c in card["current"]
        ],
        "titles": [
            {"name": t.name, "awarded_on": t.awarded_on and t.awarded_on.isoformat()}
            for t in card["titles"]
        ],
    }


CARD = PortalCard(
    key="regalia",
    label_key="regalia.portal.title",
    template="regalia/_portal.html",
    context=card,
    icon="star",
    order=40,
    section=PORTAL_RESULTS,
    out=out,
)
