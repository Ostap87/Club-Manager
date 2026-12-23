"""The personal cabinet: until when the medical certificate is valid, and the photo of a
new one on its way to the staff."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.athletes.extensions import PORTAL_DOCUMENTS, PortalCard
from app.modules.athletes.models import Athlete
from app.modules.medical import domain
from app.modules.medical.models import CertificateUpload, MedicalCertificate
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
        "upload": latest(session, CertificateUpload, club_id, athlete.id),
    }


CARD = PortalCard(
    key="medical",
    label_key="medical.portal.title",
    template="medical/_portal.html",
    context=card,
    icon="heart",
    order=60,
    section=PORTAL_DOCUMENTS,
)
