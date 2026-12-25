"""``RosterSource.spells``: when athletes were in their groups, for the arithmetic of the
attendance (who has stopped coming)."""

from __future__ import annotations

from datetime import date

from sqlalchemy import Select, or_, select
from sqlalchemy.orm import Session

from app.modules.athletes.models import Athlete
from app.modules.attendance.extensions import Spell
from app.modules.groups.models import TrainingGroup, TrainingGroupMember
from app.modules.groups.service import source_of


def spells(
    session: Session, club_id: str, who: Select[tuple[str]], first: date, today: date
) -> list[Spell]:
    """Only the groups that train now, of the member club the athlete is in now."""
    m = TrainingGroupMember
    rows = session.execute(
        select(m.athlete_id, m.group_id, m.joined_on, m.left_on)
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
    return [Spell(a, source_of(g), joined, left) for a, g, joined, left in rows]
