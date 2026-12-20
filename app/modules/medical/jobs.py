"""Daily medical check.

Registered as the core scheduled job `medical.daily_check` (see `app.core.jobs`);
run it by hand with `python -m app.cli jobs run medical.daily_check`.
"""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import club_today
from app.core.events.bus import bus
from app.core.modules.registry import ModuleAccess
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.medical.domain import EXPIRING_DAYS, current_by_athlete
from app.modules.medical.events import MedicalCertExpiring
from app.modules.medical.models import MedicalCertificate


def daily_check(session: Session, today: date | None = None) -> int:
    """Publish ``MedicalCertExpiring`` for each athlete (not deleted, not left) whose
    current certificate is valid until exactly ``today + EXPIRING_DAYS``, across all
    clubs, so each certificate fires once. ``today`` is each club's own day (its time
    zone); a caller that passes one sets it for every club. Commits the session; returns
    the count."""
    club_ids = session.scalars(
        select(MedicalCertificate.club_id).where(MedicalCertificate.deleted_at.is_(None)).distinct()
    ).all()
    # Clubs that switched the function off are left out: nothing is announced for them.
    days = {
        club_id: today or club_today(session, club_id)
        for club_id in club_ids
        if ModuleAccess(session, club_id).is_enabled("medical")
    }
    if not days:
        return 0
    certs = session.scalars(
        select(MedicalCertificate)
        .join(Athlete, Athlete.id == MedicalCertificate.athlete_id)
        .where(
            MedicalCertificate.deleted_at.is_(None),
            MedicalCertificate.club_id.in_(list(days)),
            # The earliest "today" among the clubs; each club's own is applied below.
            MedicalCertificate.valid_until >= min(days.values()),
            Athlete.deleted_at.is_(None),
            Athlete.status != AthleteStatus.LEFT.value,
        )
    ).all()
    valid = [c for c in certs if c.valid_until >= days[c.club_id]]
    n = 0
    for c in current_by_athlete(valid).values():
        if c.valid_until == days[c.club_id] + timedelta(days=EXPIRING_DAYS):
            bus.publish(
                session,
                MedicalCertExpiring(
                    club_id=c.club_id, athlete_id=c.athlete_id, valid_until=c.valid_until
                ),
            )
            n += 1
    session.commit()
    return n
