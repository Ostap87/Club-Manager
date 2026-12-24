"""``athlete.pauses``: the days a frozen membership frees an athlete from coming."""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, lazyload

from app.modules.membership import domain
from app.modules.membership.models import Membership


def pause_days(
    session: Session, club_id: str, athlete_id: str, first: date, last: date
) -> set[date]:
    """The days between ``first`` and ``last`` on which a membership of the athlete was
    frozen and no other one was valid: with a second membership the athlete trains on."""
    rows = session.scalars(
        select(Membership)
        .where(
            Membership.club_id == club_id,
            Membership.athlete_id == athlete_id,
            Membership.deleted_at.is_(None),
            Membership.start_date <= last,
        )
        .options(lazyload(Membership.plan), lazyload(Membership.payments))
    ).all()
    frozen: set[date] = set()
    for m in rows:
        for span in domain.spans(m):
            day, end = max(span.start, first), min(span.end or last, last)
            while day <= end:
                frozen.add(day)
                day += timedelta(days=1)
    return {
        day
        for day in frozen
        if not any(
            m.start_date <= day <= domain.last_day(m)
            and domain.frozen_on(domain.spans(m), day) is None
            for m in rows
        )
    }
