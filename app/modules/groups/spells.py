"""``RosterSource.spells`` and ``sizes``: when athletes were in their groups, for the
arithmetic of the attendance (who has stopped coming)."""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, date, datetime, time
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, func, or_, select
from sqlalchemy.orm import Session

from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.attendance.extensions import Spell
from app.modules.groups.models import TrainingGroup, TrainingGroupMember
from app.modules.groups.service import source_of


def _here() -> ColumnElement[bool]:
    return and_(Athlete.status == AthleteStatus.ACTIVE.value, Athlete.deleted_at.is_(None))


def _gone_on(left: date | None, here: bool, changed: datetime) -> date | None:
    """Leaving or pausing the club need not end the membership of a group, and nobody writes
    down its day: it is the last change of the card or before, as in
    ``athletes/retention.py``."""
    if here:
        return left
    return min(left or date.max, changed.date())


def _members(
    columns: tuple[Any, ...], club_id: str, who: Select[tuple[str]], first: date, today: date
) -> Select[Any]:
    """Only the groups that train now, of the member club the athlete is in now. Whoever is
    in the club no longer is left out if that was so before ``first`` (``_gone_on``)."""
    m = TrainingGroupMember
    return (
        select(*columns)
        .join(TrainingGroup, TrainingGroup.id == m.group_id)
        .join(Athlete, Athlete.id == m.athlete_id)
        .where(
            m.club_id == club_id,
            m.deleted_at.is_(None),
            m.joined_on <= today,
            or_(m.left_on.is_(None), m.left_on > first),
            m.athlete_id.in_(who),
            TrainingGroup.deleted_at.is_(None),
            TrainingGroup.is_active.is_(True),
            Athlete.member_club_id == TrainingGroup.member_club_id,
            or_(_here(), Athlete.updated_at >= datetime.combine(first, time.min, tzinfo=UTC)),
        )
    )


def spells(
    session: Session,
    club_id: str,
    who: Select[tuple[str]],
    first: date,
    today: date,
    sources: Collection[str] | None = None,
) -> list[Spell]:
    m = TrainingGroupMember
    columns = (
        *(m.athlete_id, m.group_id, m.joined_on, m.left_on, TrainingGroup.name),
        *(_here(), Athlete.updated_at),
    )
    stmt = _members(columns, club_id, who, first, today)
    if sources is not None:
        stmt = stmt.where(m.group_id.in_(sorted(s.partition(":")[2] for s in sources)))
    return [
        Spell(a, source_of(g), joined, _gone_on(left, here, changed), name)
        for a, g, joined, left, name, here, changed in session.execute(stmt)
    ]


def sizes(
    session: Session, club_id: str, who: Select[tuple[str]], first: date, today: date
) -> tuple[dict[str, int], int]:
    m = TrainingGroupMember
    of_one = func.count().over(partition_by=m.athlete_id).label("lists")
    rows = _members((m.group_id, of_one), club_id, who, first, today).subquery()
    found = session.execute(
        select(rows.c.group_id, func.count(), func.max(rows.c.lists)).group_by(rows.c.group_id)
    ).all()
    return {source_of(g): n for g, n, _ in found}, max((most for _, _, most in found), default=0)
