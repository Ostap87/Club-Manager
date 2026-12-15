"""Daily membership check.

Registered as the core scheduled job `membership.daily_check` (see `app.core.jobs`);
run it by hand with `python -m app.cli jobs run membership.daily_check`.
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
from app.modules.membership.trainings import usage_of


def daily_check(session: Session, today: date | None = None) -> int:
    """Publish ``MembershipExpiring`` for every athlete's current membership that ends
    exactly ``EXPIRING_DAYS`` from ``today`` (so each fires once), across all clubs. A
    membership whose trainings are used up is over already and is not announced by its
    date. Commits the session (events are dispatched after commit). Returns the count."""
    today = today or date.today()
    target = today + timedelta(days=EXPIRING_DAYS)
    rows = session.scalars(
        select(Membership).where(Membership.deleted_at.is_(None), Membership.end_date >= today)
    ).all()
    n = 0
    due = [m for m in current_by_athlete(rows).values() if m.end_date == target and not m.frozen]
    spent: set[str] = set()
    for club_id in {m.club_id for m in due}:
        usage = usage_of(session, club_id, [m for m in due if m.club_id == club_id])
        spent |= {mid for mid, u in usage.items() if u.spent}
    for m in due:
        if m.id not in spent:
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
