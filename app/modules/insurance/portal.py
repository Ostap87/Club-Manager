"""The personal cabinet: the athlete's insurance."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.athletes.extensions import PORTAL_DOCUMENTS, PortalCard
from app.modules.athletes.models import Athlete
from app.modules.insurance.models import InsurancePolicy
from app.modules.insurance.service import STATUS_BADGE, athlete_status


def card(session: Session, club_id: str, athlete: Athlete, today: date) -> dict[str, Any] | None:
    policies = list(
        session.scalars(
            select(InsurancePolicy).where(
                InsurancePolicy.club_id == club_id,
                InsurancePolicy.athlete_id == athlete.id,
                InsurancePolicy.deleted_at.is_(None),
            )
        )
    )
    status, current = athlete_status(policies, today)
    return {"policy": current, "status": status.value, "badge": STATUS_BADGE[status]}


CARD = PortalCard(
    key="insurance",
    label_key="insurance.portal.title",
    template="insurance/_portal.html",
    context=card,
    icon="shield",
    order=70,
    section=PORTAL_DOCUMENTS,
)
