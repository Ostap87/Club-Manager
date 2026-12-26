"""Pydantic schemas of the attendance JSON API."""

from __future__ import annotations

from datetime import date, time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.attendance.models import MarkStatus


class MarkIn(BaseModel):
    athlete_id: str = Field(max_length=26)
    status: MarkStatus


class SessionIn(BaseModel):
    member_club_id: str | None = Field(
        default=None, max_length=26, description="Required unless `source` is given"
    )
    held_on: date
    discipline_id: str | None = Field(default=None, max_length=26)
    start_time: time | None = None
    source: str | None = Field(
        default=None,
        max_length=64,
        description='Whose roster it is, e.g. "group:<id>"; it decides the club and discipline',
    )
    note: str | None = Field(
        default=None,
        max_length=500,
        description="Left out: a sheet that is opened again keeps the note it has",
    )
    marks: list[MarkIn] = Field(default_factory=list, max_length=500)


class SessionPatch(BaseModel):
    note: str | None = Field(default=None, max_length=500)
    marks: list[MarkIn] = Field(default_factory=list, max_length=500)


class MarkOut(BaseModel):
    athlete_id: str
    athlete_name: str
    status: MarkStatus
    source: str | None = Field(
        default=None, description='"qr": written by a scan at an entrance device'
    )


class SessionOut(BaseModel):
    id: str
    member_club_id: str
    held_on: date
    discipline_id: str | None
    start_time: time | None
    source: str | None = None
    coach_user_id: str | None
    note: str | None
    present: int
    absent: int
    excused: int
    deleted: bool
    marks: list[MarkOut] | None = None


class RosterAthlete(BaseModel):
    id: str
    name: str
    status: MarkStatus | None


class RosterOut(BaseModel):
    session_id: str | None
    athletes: list[RosterAthlete]
    closed: Literal["cancelled", "moved"] | None = Field(
        default=None,
        description="The training does not take place then: marks are refused (422)",
    )


class DayOut(BaseModel):
    date: date
    status: Literal["present", "absent", "excused", "not_counted"] | None = Field(
        description="`not_counted`: absent on a day the athlete did not have to come; "
        "null: only a private training that day"
    )
    trainings: int = Field(description="Trainings attended that day, without the private ones")
    private: int


class AthleteAttendanceOut(BaseModel):
    """The figures count days: two trainings in a day are one day attended."""

    athlete_id: str
    period: str
    first: date
    last: date
    present: int = Field(description="Days attended")
    total: int = Field(description="Days attended and days missed: what `pct` is of")
    excused: int
    not_counted: int
    pct: int | None
    trainings: int = Field(description="Trainings attended, without the private ones")
    private: int = Field(description="Private trainings the caller may see")
    last_visit: date | None = Field(description="Ever, not only in the period")
    days: list[DayOut]


class ProposalOut(BaseModel):
    change_id: str
    status: str = "pending"


# ---- the marking sheet ----------------------------------------------------------------------


class KeyIn(BaseModel):
    """Which sheet: a recorded one by ``session``, the training of a group by ``source``
    and ``time``, or the athletes of a member ``club`` (and a ``discipline``)."""

    day: date
    source: str | None = Field(default=None, max_length=64, description='"group:<id>"')
    time: str | None = Field(default=None, max_length=5, description='When it starts: "18:00"')
    club: str | None = Field(default=None, max_length=26)
    discipline: str | None = Field(default=None, max_length=26)
    session: str | None = Field(default=None, max_length=26)


WAS = (
    "The mark the user saw, null for none. When it is another one by now, nothing is "
    "written (422, `was`). Leave the field out to write regardless"
)


class TapIn(BaseModel):
    athlete_id: str = Field(max_length=26)
    status: MarkStatus | None = Field(description="null: take the mark back")
    was: MarkStatus | None = Field(default=None, description=WAS)

    @property
    def shown(self) -> str:
        """``was`` for ``MarkingService.mark``: empty when the client did not tell."""
        return (self.was or "none") if "was" in self.model_fields_set else ""


class SheetMarkIn(KeyIn, TapIn):
    pass


TWICE = (
    "With `present`: also mark whoever is present that day on a sheet of another group "
    "or of the member club. Without it they are left for the coach (`skipped`): it may "
    "be the same visit written twice. Another hour of the same group is never asked about"
)


class SheetRestIn(KeyIn):
    status: MarkStatus
    twice: bool = Field(default=False, description=TWICE)


class ClosedOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    moved: bool = Field(description="It takes place at another time; false: cancelled")
    reason: str
    day: date | None = Field(description="Where a moved training went")
    time: str


class FlagOut(BaseModel):
    label: str
    color: str
    title: str
    icon: str


class SheetAthleteOut(BaseModel):
    id: str
    name: str
    status: MarkStatus | None = Field(description="null: not marked yet")
    flags: list[FlagOut]
    notice: str = Field(
        default="", description="Why the athlete will not come, as told beforehand; empty: nothing"
    )
    elsewhere: str = Field(
        default="",
        description="Marked present on another sheet of the same day already: the hour and "
        'the group or the list ("18:00, Juniors"); empty: nowhere',
    )


class SheetOut(BaseModel):
    source: str
    time: str
    label: str
    day: date
    session_id: str | None
    can_mark: bool
    closed: ClosedOut | None
    present: int
    unmarked: int
    athletes: list[SheetAthleteOut]


class SkippedOut(BaseModel):
    id: str
    name: str
    reason: str = Field(description="Empty when the user has no right to it")


class RestOut(SheetOut):
    skipped: list[SkippedOut] = Field(
        default_factory=list,
        description="Left without a mark: may not train now, a notice of absence, or "
        "present on another sheet of the day (see `twice`)",
    )
    excused: list[SkippedOut] = Field(
        default_factory=list,
        description="Marked `excused` instead of `absent`: may not train now",
    )
