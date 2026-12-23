"""API of the absence notices."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

Reason = Literal["illness", "study", "family", "personal", "other"]


class AbsenceIn(BaseModel):
    """About one training (``training``: its key from the list of trainings) or, without
    it, about every training from ``first_on`` (today by default) to ``last_on``."""

    training: str | None = Field(default=None, max_length=40)
    first_on: date | None = None
    last_on: date | None = None
    reason: Reason
    note: str | None = Field(default=None, max_length=1000)


class AbsenceOut(BaseModel):
    id: str
    athlete_id: str
    group_id: str | None
    # Of one training: its day and hour as the schedule has them now.
    first_on: date
    last_on: date
    starts_at: str | None
    reason: str | None = Field(description="Not told to the staff once withdrawn")
    note: str | None
    author_name: str
    created_at: datetime
    withdrawn_at: datetime | None


class ComingOut(BaseModel):
    """A training ahead; ``notice_id``: the notice that says the athlete will not come."""

    key: str
    group_id: str
    group_name: str
    day: date
    starts_at: str
    ends_at: str
    place: str | None
    notice_id: str | None


class StaffAbsenceOut(AbsenceOut):
    athlete_name: str
    groups: list[str]
    held: bool = Field(description="False: the training was cancelled since")
