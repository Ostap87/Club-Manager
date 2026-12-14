"""API schemas of training groups and the weekly schedule."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict, Field


class GroupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, description="Required when creating")
    member_club_id: str | None = Field(default=None, description="Required when creating")
    discipline_id: str | None = None
    coach_user_id: str | None = Field(default=None, description="The coach who leads it")
    color: str | None = None
    note: str | None = None
    is_active: bool | None = None


class SlotIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    weekday: int = Field(description="1 (Monday) to 7 (Sunday)")
    starts_at: str = Field(description="HH:MM")
    ends_at: str = Field(description="HH:MM, later than starts_at")
    place: str | None = None
    started_on: date | None = Field(
        default=None, description="First day on the schedule; default: today"
    )


class SlotOut(BaseModel):
    id: str
    weekday: int
    starts_at: str
    ends_at: str
    place: str | None
    started_on: date


class GroupOut(BaseModel):
    id: str
    name: str
    member_club_id: str
    discipline_id: str | None
    coach_user_id: str | None
    color: str
    note: str | None
    is_active: bool
    members: int
    slots: list[SlotOut]


class MembersIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    athlete_ids: list[str] = Field(max_length=500)


class MemberOut(BaseModel):
    athlete_id: str
    athlete_name: str
    joined_on: date


class ScheduleCellOut(BaseModel):
    date: date
    weekday: int
    starts_at: str
    ends_at: str
    place: str | None
    group_id: str
    group_name: str
    member_club_id: str
    discipline_id: str | None
    coach_user_id: str | None
    members: int
    # The attendance session of this training, when it was marked and the caller may
    # read attendance.
    session_id: str | None
    present: int | None


class TrainingPlanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    week: date | None = Field(default=None, description="Any date of the week; default: today")
    theme: str | None = Field(default=None, description="A few words, up to 200 characters")
    content: str | None = Field(
        default=None, description="Techniques, drills; up to 4000 characters"
    )


class TrainingPlanOut(BaseModel):
    group_id: str
    group_name: str
    week_start: date
    theme: str
    content: str | None
