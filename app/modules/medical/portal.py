"""The personal cabinet: until when the medical certificate is valid."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.modules.athletes.extensions import PORTAL_DOCUMENTS, PortalBrief, PortalCard
from app.modules.athletes.models import Athlete
from app.modules.medical import domain
from app.modules.medical.models import MedicalCertificate


def card(session: Session, club_id: str, athlete: Athlete, today: date) -> dict[str, Any] | None:
    certs = session.scalars(
        select(MedicalCertificate).where(
            MedicalCertificate.club_id == club_id,
            MedicalCertificate.athlete_id == athlete.id,
            MedicalCertificate.deleted_at.is_(None),
        )
    )
    current = domain.current_by_athlete(certs).get(athlete.id)
    status = domain.status(current, today)
    return {"cert": current, "status": status.value, "badge": domain.STATUS_BADGE[status]}


# What is worth a line on the first page, and how pressing it is.
BRIEF = {"missing": "warning", "expired": "danger", "expiring": "warning"}


def brief(
    session: Session, ctx: ClubContext, athlete: Athlete, card: dict[str, Any], t: Translator
) -> list[PortalBrief]:
    status, cert = card["status"], card["cert"]
    if status not in BRIEF:
        return []
    until = f"{cert.valid_until:%d.%m.%Y}" if cert else ""
    return [PortalBrief(t.gettext(f"medical.portal.brief.{status}", date=until), BRIEF[status])]


def out(card: dict[str, Any]) -> dict[str, Any]:
    cert = card["cert"]
    return {
        "status": card["status"],
        "valid_until": cert.valid_until.isoformat() if cert else None,
    }


CARD = PortalCard(
    key="medical",
    label_key="medical.portal.title",
    template="medical/_portal.html",
    context=card,
    icon="heart",
    order=60,
    section=PORTAL_DOCUMENTS,
    brief=brief,
    out=out,
)
