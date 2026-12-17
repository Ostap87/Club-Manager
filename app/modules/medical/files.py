"""The medical certificates of an athlete, for the warning and the file clean-up of a
deletion for good (``athlete.files``)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.athletes.extensions import AthleteDocuments, AthleteFiles
from app.modules.medical.models import MedicalCertificate


def documents(session: Session, club_id: str, athlete_id: str) -> AthleteDocuments | None:
    rows = session.execute(
        select(MedicalCertificate.file_key).where(
            MedicalCertificate.club_id == club_id, MedicalCertificate.athlete_id == athlete_id
        )
    ).all()
    if not rows:
        return None
    keys = tuple(k for (k,) in rows if k)
    return AthleteDocuments("medical.files.label", len(rows), keys)


FILES = AthleteFiles("medical", documents, order=30)
