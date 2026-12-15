"""The personal cabinet: the athlete's membership and what is left to pay."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.athletes.extensions import PortalCard
from app.modules.athletes.models import Athlete
from app.modules.membership import domain, trainings
from app.modules.membership.models import Membership


def card(session: Session, club_id: str, athlete: Athlete, today: date) -> dict[str, Any] | None:
    current = session.scalars(
        select(Membership)
        .where(
            Membership.club_id == club_id,
            Membership.athlete_id == athlete.id,
            Membership.deleted_at.is_(None),
        )
        .order_by(Membership.end_date.desc(), Membership.start_date.desc())
        .limit(1)
    ).first()
    if current is None:
        return None
    # Only this athlete's own membership and its own numbers: no list of trainings.
    usage = trainings.usage_of(session, club_id, [current]).get(current.id)
    status = trainings.state(current, today, usage)
    debt = domain.debt(current)
    return {
        "m": current,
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
