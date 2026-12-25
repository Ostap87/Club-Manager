"""``RosterSource.spells`` and ``sizes``: when athletes were in their groups, for the
arithmetic of the attendance (who has stopped coming)."""

from __future__ import annotations

from collections.abc import Collection
from datetime import date
from typing import Any

from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session

from app.modules.athletes.models import Athlete
from app.modules.attendance.extensions import Spell
from app.modules.groups.models import TrainingGroup, TrainingGroupMember
from app.modules.groups.service import source_of


def _members(
    columns: tuple[Any, ...], club_id: str, who: Select[tuple[str]], first: date, today: date
) -> Select[Any]:
    """Only the groups that train now, of the member club the athlete is in now."""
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
    columns = (m.athlete_id, m.group_id, m.joined_on, m.left_on, TrainingGroup.name)
    stmt = _members(columns, club_id, who, first, today)
    if sources is not None:
        stmt = stmt.where(m.group_id.in_(sorted(s.partition(":")[2] for s in sources)))
    return [Spell(a, source_of(g), *rest) for a, g, *rest in session.execute(stmt)]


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
