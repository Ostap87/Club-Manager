"""The insurance policies of an athlete, for the warning and the file clean-up of a
deletion for good (``athlete.files``)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.athletes.extensions import AthleteDocuments, AthleteFiles
from app.modules.insurance.models import InsurancePolicy, PolicyUpload


def documents(session: Session, club_id: str, athlete_id: str) -> AthleteDocuments | None:
    rows = session.execute(
        select(InsurancePolicy.scan_key).where(
            InsurancePolicy.club_id == club_id, InsurancePolicy.athlete_id == athlete_id
        )
    ).all()
    # Photos sent from the cabinet that still wait for a check.
    sent = session.scalars(
        select(PolicyUpload.file_key).where(
            PolicyUpload.club_id == club_id,
            PolicyUpload.athlete_id == athlete_id,
            PolicyUpload.file_key.is_not(None),
        )
    ).all()
    if not rows and not sent:
        return None
    keys = tuple(k for k in (*(k for (k,) in rows), *sent) if k)
    return AthleteDocuments("insurance.files.label", len(rows) + len(sent), keys)


FILES = AthleteFiles("insurance", documents, order=40)
