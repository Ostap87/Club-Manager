"""The JSON of ``/api/v1/today``."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, Field

from app.modules.attendance.models import MarkStatus
from app.modules.attendance.schemas import ClosedOut, FlagOut, RestOut


class TrainingKey(BaseModel):
    """Which training of today."""

    source: str = Field(max_length=64, description='Whose training it is: "group:<id>"')
    time: str = Field(max_length=5, description='When it starts: "18:00"')
    day: date | None = Field(
        default=None, description="Today, as the client sees it; another day is refused"
    )


class MarkIn(TrainingKey):
    athlete_id: str = Field(max_length=26)
    status: MarkStatus | None = Field(description="null: take the mark back")


class RestIn(TrainingKey):
    status: MarkStatus


class ScanIn(TrainingKey):
    code: str = Field(max_length=200)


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


class ActionOut(BaseModel):
    key: str
    label: str
    href: str


class SheetOut(RestOut):
    actions: list[ActionOut]


class ScanOut(BaseModel):
    result: str
    tone: str
    name: str
    message: str
