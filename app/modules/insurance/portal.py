"""The personal cabinet: the athlete's insurance."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.modules.athletes.extensions import PORTAL_DOCUMENTS, PortalBrief, PortalCard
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


# What is worth a line on the first page, and how pressing it is.
BRIEF = {"none": "warning", "expired": "danger", "expiring": "warning"}


def brief(
    session: Session, ctx: ClubContext, athlete: Athlete, card: dict[str, Any], t: Translator
) -> list[PortalBrief]:
    status, policy = card["status"], card["policy"]
    if status not in BRIEF:
        return []
    until = f"{policy.valid_until:%d.%m.%Y}" if policy else ""
    return [PortalBrief(t.gettext(f"insurance.portal.brief.{status}", date=until), BRIEF[status])]


def out(card: dict[str, Any]) -> dict[str, Any]:
    policy = card["policy"]
    return {
        "status": card["status"],
        "provider": policy.provider if policy else None,
        "valid_until": policy.valid_until.isoformat() if policy else None,
    }


CARD = PortalCard(
    key="insurance",
    label_key="insurance.portal.title",
    template="insurance/_portal.html",
    context=card,
    icon="shield",
    order=70,
    section=PORTAL_DOCUMENTS,
    brief=brief,
    out=out,
)
