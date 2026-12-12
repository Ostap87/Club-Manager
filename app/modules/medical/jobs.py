"""Daily medical check, to be wired to a scheduler by the platform.

Not hooked into the backup scheduler (that code belongs to another change); call
``daily_check(session)`` once a day, e.g. from a small scheduler job or a cron'd CLI.
"""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.events.bus import bus
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.medical.domain import EXPIRING_DAYS, current_by_athlete
from app.modules.medical.events import MedicalCertExpiring
from app.modules.medical.models import MedicalCertificate


def daily_check(session: Session, today: date | None = None) -> int:
    """Publish ``MedicalCertExpiring`` for each athlete (not deleted, not left) whose
    current certificate is valid until exactly ``today + EXPIRING_DAYS``, across all
    clubs, so each certificate fires once. Commits the session; returns the count."""
    today = today or date.today()
    target = today + timedelta(days=EXPIRING_DAYS)
    certs = session.scalars(
        select(MedicalCertificate)
        .join(Athlete, Athlete.id == MedicalCertificate.athlete_id)
        .where(
            MedicalCertificate.deleted_at.is_(None),
            MedicalCertificate.valid_until >= today,
            Athlete.deleted_at.is_(None),
            Athlete.status != AthleteStatus.LEFT.value,
        )
    ).all()
    n = 0
    for c in current_by_athlete(certs).values():
        if c.valid_until == target:
            bus.publish(
                session,
                MedicalCertExpiring(
                    club_id=c.club_id, athlete_id=c.athlete_id, valid_until=c.valid_until
                ),
            )
            n += 1
    session.commit()
    return n
