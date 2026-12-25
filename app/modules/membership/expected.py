"""``athlete.expected``: whoever has a valid membership is expected at trainings, since it
began or since its last freeze ended."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, lazyload

from app.modules.membership import domain
from app.modules.membership.domain import Status
from app.modules.membership.models import Membership
from app.modules.membership.service import standings

VALID = (Status.ACTIVE, Status.EXPIRING)


def expected_since(
    session: Session, club_id: str, athlete_ids: Sequence[str], _first: date, today: date
) -> dict[str, date]:
    """Not in the answer: no membership, or one that has not begun, is over, used up or
    frozen today."""
    live: list[Membership] = []
    for i in range(0, len(athlete_ids), 500):
        live += session.scalars(
            select(Membership)
            .where(
                Membership.club_id == club_id,
                Membership.deleted_at.is_(None),
                Membership.athlete_id.in_(athlete_ids[i : i + 500]),
            )
            .options(lazyload(Membership.payments))
        )
    out: dict[str, date] = {}
    for athlete_id, now in standings(session, club_id, live, today).items():
        if now.status not in VALID:
            continue
        thawed = [
            span.end + timedelta(days=1)
            for span in domain.spans(now.current)
            if span.end is not None and span.end < today
        ]
        out[athlete_id] = max([now.current.start_date, *thawed])
    return out
