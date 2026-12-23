"""The personal cabinet: the athlete's insurance, and the photo of a new policy on its way
to the staff."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.athletes.extensions import PORTAL_DOCUMENTS, PortalCard
from app.modules.athletes.models import Athlete
from app.modules.insurance.models import InsurancePolicy, PolicyUpload
from app.modules.insurance.service import STATUS_BADGE, athlete_status
from app.modules.portal.uploads import latest


def card(session: Session, club_id: str, athlete: Athlete, today: date) -> dict[str, Any]:
    policies = list(
        session.scalars(
            select(InsurancePolicy)
            .where(
                InsurancePolicy.club_id == club_id,
                InsurancePolicy.athlete_id == athlete.id,
                InsurancePolicy.deleted_at.is_(None),
            )
            .order_by(InsurancePolicy.valid_until)
        )
    )
    status, current = athlete_status(policies, today)
    return {
        "athlete": athlete,
        "policy": current,
        "status": status.value,
        "badge": STATUS_BADGE[status],
        # Bought for one competition: they do not count for the state above, but a family
        # that sent one looks for it here.
        "for_events": [p for p in policies if p.tournament_id and p.valid_until >= today],
        "upload": latest(session, PolicyUpload, club_id, athlete.id),
        "today": today,
    }


CARD = PortalCard(
    key="insurance",
    label_key="insurance.portal.title",
    template="insurance/_portal.html",
    context=card,
    icon="shield",
    order=70,
    section=PORTAL_DOCUMENTS,
)
