"""The insurance policies of athletes, for the warning and the file clean-up of a
deletion for good (``athlete.files``)."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.athletes.extensions import AthleteDocuments, AthleteFiles
from app.modules.insurance.models import InsurancePolicy, PolicyUpload


def documents(
    session: Session, club_id: str, athlete_ids: Sequence[str]
) -> dict[str, AthleteDocuments]:
    keys: dict[str, list[str | None]] = {}
    for athlete_id, key in session.execute(
        select(InsurancePolicy.athlete_id, InsurancePolicy.scan_key).where(
            InsurancePolicy.club_id == club_id, InsurancePolicy.athlete_id.in_(athlete_ids)
        )
    ):
        keys.setdefault(athlete_id, []).append(key)
    # Photos sent from the cabinet that still wait for a check.
    for athlete_id, key in session.execute(
        select(PolicyUpload.athlete_id, PolicyUpload.file_key).where(
            PolicyUpload.club_id == club_id,
            PolicyUpload.athlete_id.in_(athlete_ids),
            PolicyUpload.file_key.is_not(None),
        )
    ):
        keys.setdefault(athlete_id, []).append(key)
    return {
        i: AthleteDocuments("insurance.files.label", len(own), tuple(k for k in own if k))
        for i, own in keys.items()
    }


FILES = AthleteFiles("insurance", documents, order=40)
