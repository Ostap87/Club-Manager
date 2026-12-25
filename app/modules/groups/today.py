"""The training groups an athlete is in on a day, for the pages of other modules: a lesson
and an announcement for a group both ask on the first page of the cabinet."""

from __future__ import annotations

from datetime import date

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.db import read_once
from app.modules.groups.models import TrainingGroup, TrainingGroupMember


def group_ids(session: Session, club_id: str, athlete_id: str, today: date) -> frozenset[str]:
    def read() -> frozenset[str]:
        return frozenset(
            session.scalars(
                select(TrainingGroup.id)
                .join(TrainingGroupMember, TrainingGroupMember.group_id == TrainingGroup.id)
                .where(
                    TrainingGroup.club_id == club_id,
                    TrainingGroup.deleted_at.is_(None),
                    TrainingGroupMember.athlete_id == athlete_id,
                    TrainingGroupMember.deleted_at.is_(None),
                    TrainingGroupMember.joined_on <= today,
                    or_(
                        TrainingGroupMember.left_on.is_(None),
                        TrainingGroupMember.left_on >= today,
                    ),
                )
            )
        )

    return read_once(session, ("groups.today", club_id, athlete_id, today), read)
