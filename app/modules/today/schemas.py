"""The JSON of ``/api/v1/today``."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict, Field

from app.modules.attendance.models import MarkStatus


class TrainingKey(BaseModel):
    """Which training of today."""

    source: str = Field(max_length=64, description='Whose training it is: "group:<id>"')
    time: str = Field(max_length=5, description='When it starts: "18:00"')
    day: date | None = Field(
        default=None, description="Today, as the client sees it; another day is refused"
    )


class MarkIn(TrainingKey):
    athlete_id: str = Field(max_length=26)
    status: MarkStatus


class RestIn(TrainingKey):
    status: MarkStatus


class ScanIn(TrainingKey):
    code: str = Field(max_length=200)


class ClosedOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    moved: bool = Field(description="It takes place at another time; false: cancelled")
    reason: str
    day: date | None = Field(description="Where a moved training went")
    time: str


class TrainingOut(BaseModel):
    source: str
    time: str
    end: str
    label: str
    note: str
    own: bool
    total: int
    present: int | None = Field(description="null: not marked yet")
    closed: ClosedOut | None = Field(description="It does not take place: cannot be marked")


class FlagOut(BaseModel):
    label: str
    color: str
    title: str
    icon: str


class PersonOut(BaseModel):
    id: str
    name: str
    flags: list[FlagOut]


class ExtraOut(BaseModel):
    key: str = Field(description='"private_training:<id>"')
    time: str
    end: str
    label: str
    note: str
    status: str
    href: str
    athletes: list[PersonOut]
    others: int = Field(description="Taking part, but not shown to the user")


class DayOut(BaseModel):
    day: date
    trainings: list[TrainingOut]
    extra: list[ExtraOut] = Field(
        description="The user's own trainings outside the groups: the private ones"
    )


class AthleteOut(BaseModel):
    id: str
    name: str
    status: MarkStatus | None = Field(description="null: not marked yet")
    flags: list[FlagOut]


class ActionOut(BaseModel):
    key: str
    label: str
    href: str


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
    athletes: list[AthleteOut]
    actions: list[ActionOut]


class ScanOut(BaseModel):
    result: str
    tone: str
    name: str
    message: str
