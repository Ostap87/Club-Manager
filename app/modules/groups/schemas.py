"""API schemas of training groups and the weekly schedule."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class GroupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, description="Required when creating")
    member_club_id: str | None = Field(default=None, description="Required when creating")
    discipline_id: str | None = None
    coach_user_id: str | None = Field(
        default=None,
        description=(
            "The coach who leads it. Required unless a responsible person is given; "
            "a coach who creates a group and names nobody is its coach"
        ),
    )
    responsible_user_id: str | None = Field(
        default=None, description="For a group without a coach: one of the club's staff"
    )
    responsible_name: str | None = Field(
        default=None,
        description="For a group without a coach: a person from outside the club (with a phone)",
    )
    responsible_phone: str | None = Field(
        default=None, description="The outside responsible person's phone"
    )
    color: str | None = None
    note: str | None = None
    is_active: bool | None = None
    capacity: int | None = Field(
        default=None,
        ge=1,
        le=1000,
        description="Limit of places; null (the default): no limit",
    )


class SlotIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    weekday: int = Field(description="1 (Monday) to 7 (Sunday)")
    starts_at: str = Field(description="HH:MM")
    ends_at: str = Field(
        default="",
        description="HH:MM, later than starts_at; empty (the default): 90 minutes after it",
    )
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
    responsible_user_id: str | None
    responsible_name: str | None
    responsible_phone: str | None = Field(description="E.164")
    unattended: bool = Field(
        description="Neither a coach nor a responsible person (a group made before the rule)"
    )
    color: str
    note: str | None
    is_active: bool
    members: int
    # Places: the limit (null: none), how many are taken (current members who have
    # not left the club; a pause keeps the place), how many are free (null without a
    # limit) and how many athletes wait in the queue.
    capacity: int | None
    places_taken: int
    places_free: int | None
    is_full: bool
    waiting: int
    slots: list[SlotOut]


class MembersIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    athlete_ids: list[str] = Field(max_length=500)
    over_limit: bool = Field(
        default=False,
        description="Add over the limit of places: administrators only, audited",
    )


class MemberOut(BaseModel):
    athlete_id: str
    athlete_name: str
    joined_on: date


class WaitlistIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    athlete_ids: list[str] = Field(max_length=500)
    note: str | None = Field(default=None, description="Up to 500 characters")


class WaitlistMoveIn(BaseModel):
    """Either the new ``position`` (1 is the first) or one step ``direction``."""

    model_config = ConfigDict(extra="forbid")

    position: int | None = Field(default=None, ge=1)
    direction: Literal["up", "down"] | None = None


class WaitlistEntryOut(BaseModel):
    id: str
    athlete_id: str
    athlete_name: str
    position: int
    added_on: date
    note: str | None
    added_by: str | None = Field(description="The user who put the athlete in the queue")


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
