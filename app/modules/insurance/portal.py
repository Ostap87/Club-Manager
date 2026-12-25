"""The personal cabinet: the athlete's insurance, and the photo of a new policy on its way
to the staff."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.modules.athletes.extensions import PORTAL_DOCUMENTS, PortalBrief, PortalCard
from app.modules.athletes.models import Athlete
from app.modules.insurance.models import InsurancePolicy, PolicyUpload
from app.modules.insurance.service import (
    STATUS_BADGE,
    athlete_status,
    compared,
    dates_to_check,
    own_dates,
)
from app.modules.portal.models import PENDING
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
    doubtful = [p for p in policies if dates_to_check(p, today)]
    return {
        "athlete": athlete,
        "policy": current,
        "status": status.value,
        "badge": STATUS_BADGE[status],
        # Bought for one competition: they do not count for the state above, but a family
        # that sent one looks for it here.
        "for_events": [
            p for p in policies if not p.general and p.valid_until >= today and p not in doubtful
        ],
        # A tournament hidden from the cabinets does not tell its days here either.
        "to_check": [
            own_dates(p) if p.tournament.hidden else compared(p, p.tournament) for p in doubtful
        ],
        "upload": latest(session, PolicyUpload, club_id, athlete.id, since=current),
        "today": today,
    }


# What is worth a line on the first page, and how pressing it is.
BRIEF = {"none": "warning", "expired": "danger", "expiring": "warning"}


def brief(
    session: Session, ctx: ClubContext, athlete: Athlete, card: dict[str, Any], t: Translator
) -> list[PortalBrief]:
    status, policy, photo = card["status"], card["policy"], card["upload"]
    if photo is not None:
        if photo.status == PENDING:  # done what the person can do: nothing alarming
            return [PortalBrief(t.gettext("insurance.portal.brief.photo_waiting"), "muted")]
        tone = "danger" if status == "expired" else "warning"
        return [PortalBrief(t.gettext("insurance.portal.brief.photo_declined"), tone)]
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
        "photo": card["upload"].status if card["upload"] else None,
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
