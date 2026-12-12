"""Daily membership check, to be wired to a scheduler by the platform.

Not hooked into the backup scheduler (that code belongs to another change); call
``daily_check(session)`` once a day, e.g. from a small scheduler job or a cron'd CLI.
"""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.events.bus import bus
from app.modules.membership.domain import EXPIRING_DAYS
from app.modules.membership.events import MembershipExpiring
from app.modules.membership.models import Membership
from app.modules.membership.service import current_by_athlete


def daily_check(session: Session, today: date | None = None) -> int:
    """Publish ``MembershipExpiring`` for every athlete's current membership that ends
    exactly ``EXPIRING_DAYS`` from ``today`` (so each fires once), across all clubs.
    Commits the session (events are dispatched after commit). Returns the count."""
    today = today or date.today()
    target = today + timedelta(days=EXPIRING_DAYS)
    rows = session.scalars(
        select(Membership).where(Membership.deleted_at.is_(None), Membership.end_date >= today)
    ).all()
    n = 0
    for m in current_by_athlete(rows).values():
        if m.end_date == target and not m.frozen:
            bus.publish(
                session,
                MembershipExpiring(
                    club_id=m.club_id,
                    membership_id=m.id,
                    athlete_id=m.athlete_id,
                    end_date=m.end_date,
                ),
            )
            n += 1
    session.commit()
    return n
