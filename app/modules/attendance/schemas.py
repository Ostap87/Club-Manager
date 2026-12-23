"""Pydantic schemas of the attendance JSON API."""

from __future__ import annotations

from datetime import date, time
from typing import Literal

from pydantic import BaseModel, Field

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
    note: str | None = Field(default=None, max_length=500)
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


class AthleteAttendanceOut(BaseModel):
    athlete_id: str
    present: int
    total: int
    excused: int
    pct: int | None
    last_visit: date | None


class ProposalOut(BaseModel):
    change_id: str
    status: str = "pending"
