"""The personal cabinet: the athlete's membership and what is left to pay."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import club_today
from app.modules.athletes.extensions import PortalCard
from app.modules.athletes.models import Athlete
from app.modules.membership import domain, freezes, trainings
from app.modules.membership.models import Membership
from app.modules.membership.service import current_by_athlete


def card(session: Session, club_id: str, athlete: Athlete, today: date) -> dict[str, Any] | None:
    # The last day and "frozen now" depend on what day it is in the club: the club's own
    # clock is asked rather than the caller's day (the cabinet still passes the server's).
    today = club_today(session, club_id)
    own = session.scalars(
        select(Membership).where(
            Membership.club_id == club_id,
            Membership.athlete_id == athlete.id,
            Membership.deleted_at.is_(None),
        )
    ).all()
    # The one that ends last, by its end date with the freeze periods.
    current = current_by_athlete(own, today).get(athlete.id)
    if current is None:
        return None
    # Only this athlete's own membership and its own numbers: no list of trainings.
    usage = trainings.usage_of(session, club_id, [current]).get(current.id)
    status = trainings.state(current, today, usage)
    debt = domain.debt(current)
    return {
        "m": current,
        # The freeze: whether it is frozen now and until when, and the last day with it.
        "fz": freezes.overview(current, today),
        "usage": usage,
        "status": status.value,
        "badge": domain.STATUS_BADGE[status],
        "debt": domain.fmt_money(debt, current.currency) if debt > 0 else "",
    }


CARD = PortalCard(
    key="membership",
    label_key="membership.portal.title",
    template="membership/_portal.html",
    context=card,
    icon="wallet",
    order=30,
)
