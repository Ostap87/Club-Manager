"""The medical certificates of athletes, for the warning and the file clean-up of a
deletion for good (``athlete.files``)."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.athletes.extensions import AthleteDocuments, AthleteFiles
from app.modules.medical.models import CertificateUpload, MedicalCertificate


def documents(
    session: Session, club_id: str, athlete_ids: Sequence[str]
) -> dict[str, AthleteDocuments]:
    keys: dict[str, list[str | None]] = {}
    for athlete_id, key in session.execute(
        select(MedicalCertificate.athlete_id, MedicalCertificate.file_key).where(
            MedicalCertificate.club_id == club_id, MedicalCertificate.athlete_id.in_(athlete_ids)
        )
    ):
        keys.setdefault(athlete_id, []).append(key)
    # Photos sent from the cabinet that still wait for a check.
    for athlete_id, key in session.execute(
        select(CertificateUpload.athlete_id, CertificateUpload.file_key).where(
            CertificateUpload.club_id == club_id,
            CertificateUpload.athlete_id.in_(athlete_ids),
            CertificateUpload.file_key.is_not(None),
        )
    ):
        keys.setdefault(athlete_id, []).append(key)
    return {
        i: AthleteDocuments("medical.files.label", len(own), tuple(k for k in own if k))
        for i, own in keys.items()
    }


FILES = AthleteFiles("medical", documents, order=30)
