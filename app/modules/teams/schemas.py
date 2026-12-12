"""API schemas of the teams module."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, Field


class TeamIn(BaseModel):
    name: str | None = None
    tournament_id: str | None = None
    discipline_id: str | None = None
    member_club_id: str | None = None
    starts_on: date | None = None
    ends_on: date | None = None
    destination: str | None = None
    status: str | None = None
    notes: str | None = None


class TeamOut(BaseModel):
    id: str
    name: str
    tournament_id: str | None
    discipline_id: str | None
    member_club_id: str | None
    starts_on: date | None
    ends_on: date | None
    destination: str | None
    status: str
    notes: str | None
    members: int = 0
    confirmed: int = 0
    staff: int = 0
    deleted: bool = False


class MembersIn(BaseModel):
    athlete_ids: list[str] = Field(min_length=1, max_length=500)
    role: str = "athlete"


class MemberIn(BaseModel):
    role: str | None = None
    status: str | None = None
    discipline_id: str | None = None
    weight_class: str | None = None
    age_category: str | None = None
    travels: bool | None = None
    needs_accommodation: bool | None = None
    notes: str | None = None


class MemberOut(BaseModel):
    id: str
    athlete_id: str
    name: str
    role: str
    status: str
    discipline_id: str | None
    weight_class: str | None
    age_category: str | None
    travels: bool
    needs_accommodation: bool
    notes: str | None


class StaffIn(BaseModel):
    user_id: str | None = None
    name: str | None = None
    role: str = "coach"
    travels: bool = True
    phone: str | None = None
    notes: str | None = None


class StaffPatch(BaseModel):
    user_id: str | None = None
    name: str | None = None
    role: str | None = None
    travels: bool | None = None
    phone: str | None = None
    notes: str | None = None


class StaffOut(BaseModel):
    id: str
    user_id: str | None
    name: str
    role: str
    travels: bool
    phone: str | None
    notes: str | None


class LegIn(BaseModel):
    kind: str = "other"
    title: str
    place: str | None = None
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    transport: str = "none"
    details: str | None = None
    map_url: str | None = None
    member_ids: list[str] = Field(default_factory=list)
    staff_ids: list[str] = Field(default_factory=list)


class LegPatch(BaseModel):
    """Only the fields sent are changed; ``member_ids`` / ``staff_ids`` replace the list."""

    kind: str | None = None
    title: str | None = None
    place: str | None = None
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    transport: str | None = None
    details: str | None = None
    map_url: str | None = None
    member_ids: list[str] | None = None
    staff_ids: list[str] | None = None


class LegOut(BaseModel):
    id: str
    kind: str
    title: str
    place: str | None
    starts_at: datetime | None
    ends_at: datetime | None
    transport: str
    details: str | None
    map_url: str | None
    order: int
    member_ids: list[str]
    staff_ids: list[str]


class RosterOut(BaseModel):
    members: list[MemberOut]
    hidden: int = Field(description="Athletes on the team the caller may not see")


class TeamDetailOut(TeamOut):
    roster: RosterOut
    staff_people: list[StaffOut]
    legs: list[LegOut]


class TeamProposalOut(BaseModel):
    """Returned with HTTP 202 when the change went to admin approval."""

    change_id: str
    status: str
    proposed: list[str]
