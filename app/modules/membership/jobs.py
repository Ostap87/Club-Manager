"""Daily membership check.

Registered as the core scheduled job `membership.daily_check` (see `app.core.jobs`);
run it by hand with `python -m app.cli jobs run membership.daily_check`.
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.clock import club_today
from app.core.events.bus import bus
from app.core.modules.registry import ModuleAccess
from app.modules.membership import domain
from app.modules.membership.domain import EXPIRING_DAYS
from app.modules.membership.events import MembershipExpiring
from app.modules.membership.models import Membership, MembershipFreeze
from app.modules.membership.service import pick_current
from app.modules.membership.trainings import usage_of


def daily_check(session: Session, today: date | None = None) -> int:
    """Publish ``MembershipExpiring`` for every athlete's current membership whose last
    day (with its freeze periods) is ``EXPIRING_DAYS`` from today, across all clubs.
    "Today" is each club's own day (``today`` names one day for all of them: tests, a
    run by hand). A membership whose trainings are used up is over already and is not
    announced by its date, nor is one that has not begun or is followed by the next one.

    Around a freeze the rule is the reminders' (``domain.expiry_due``): when every
    freeze has a last day the end is certain, so the event goes out on its day also when
    that day is frozen; a freeze without a last day, running or still to come, makes it
    silent; once the latest freeze is over with fewer than ``EXPIRING_DAYS`` days left,
    the event goes out then. It is published once per membership and last day:
    ``Membership.expiring_told`` remembers the last day it was published for, so
    running the job again, or a freeze that ends after the event went out on its day,
    does not repeat it.

    Commits the session (events are dispatched after commit). Returns the count."""
    n = 0
    for club_id in session.scalars(select(Membership.club_id).distinct()).all():
        if not ModuleAccess(session, club_id).is_enabled("membership"):
            continue  # switched off for that club: nothing is announced
        day = today or club_today(session, club_id)
        frozen = select(MembershipFreeze.membership_id).where(
            MembershipFreeze.club_id == club_id, MembershipFreeze.deleted_at.is_(None)
        )
        rows = session.scalars(
            select(Membership).where(
                Membership.club_id == club_id,
                Membership.deleted_at.is_(None),
                # Not over by the entered date, or made longer by a freeze.
                or_(Membership.end_date >= day, Membership.id.in_(frozen)),
            )
        ).all()
        due = {}
        for m, ahead in pick_current(rows, day).values():
            if ahead or m.start_date > day:
                continue  # renewed already, or has not begun
            ends = domain.expiry_due(m.end_date, domain.spans(m), day, EXPIRING_DAYS)
            if ends is not None and m.expiring_told != ends:
                due[m.id] = (m, ends)
        found = usage_of(session, club_id, [m for m, _ in due.values()])
        spent = {mid for mid, u in found.items() if u.spent}
        for m, ends in due.values():
            if m.id not in spent:
                bus.publish(
                    session,
                    MembershipExpiring(
                        club_id=m.club_id,
                        membership_id=m.id,
                        athlete_id=m.athlete_id,
                        end_date=ends,
                    ),
                )
                m.expiring_told = ends
                n += 1
    session.commit()
    return n
