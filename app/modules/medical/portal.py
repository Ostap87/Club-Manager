"""The personal cabinet: until when the medical certificate is valid, and the photo of a
new one on its way to the staff."""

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
from app.modules.medical.models import CertificateUpload, MedicalCertificate
from app.modules.portal.models import PENDING
from app.modules.portal.uploads import latest


def card(session: Session, club_id: str, athlete: Athlete, today: date) -> dict[str, Any]:
    certs = session.scalars(
        select(MedicalCertificate).where(
            MedicalCertificate.club_id == club_id,
            MedicalCertificate.athlete_id == athlete.id,
            MedicalCertificate.deleted_at.is_(None),
        )
    )
    current = domain.current_by_athlete(certs).get(athlete.id)
    status = domain.status(current, today)
    return {
        "athlete": athlete,
        "cert": current,
        "status": status.value,
        "badge": domain.STATUS_BADGE[status],
        "upload": latest(session, CertificateUpload, club_id, athlete.id, since=current),
    }


# What is worth a line on the first page, and how pressing it is.
BRIEF = {"missing": "warning", "expired": "danger", "expiring": "warning"}


def brief(
    session: Session, ctx: ClubContext, athlete: Athlete, card: dict[str, Any], t: Translator
) -> list[PortalBrief]:
    status, cert, photo = card["status"], card["cert"], card["upload"]
    if photo is not None:
        if photo.status == PENDING:  # done what the person can do: nothing alarming
            return [PortalBrief(t.gettext("medical.portal.brief.photo_waiting"), "muted")]
        tone = "danger" if status == "expired" else "warning"
        return [PortalBrief(t.gettext("medical.portal.brief.photo_declined"), tone)]
    if status not in BRIEF:
        return []
    until = f"{cert.valid_until:%d.%m.%Y}" if cert else ""
    return [PortalBrief(t.gettext(f"medical.portal.brief.{status}", date=until), BRIEF[status])]


def out(card: dict[str, Any]) -> dict[str, Any]:
    cert = card["cert"]
    return {
        "status": card["status"],
        "valid_until": cert.valid_until.isoformat() if cert else None,
        "photo": card["upload"].status if card["upload"] else None,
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
