"""What the medical module puts into the administrator's trash (``app/core/trash.py``)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.purge import purge_kind
from app.core.trash import TrashKind, day, join
from app.modules.athletes.models import Athlete
from app.modules.athletes.trash import athlete_name
from app.modules.medical.models import MedicalCertificate


def _certificate(session: Session, c: MedicalCertificate) -> str:
    return join(athlete_name(session, c.athlete_id), day(c.valid_until), c.issuer)


KINDS = [
    TrashKind(
        "medical_certificate",
        MedicalCertificate,
        "medical.trash.certificate",
        _certificate,
        parents=(("athlete_id", Athlete),),
        # The scan leaves the disk after the commit.
        purge=purge_kind(files=lambda c: [c.file_key]),
        order=55,
    ),
]
