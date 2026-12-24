"""API schemas of the personal cabinet and of the access to it."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.modules.athletes.schemas import WAYS_HELP, ParentIn


class MyAthleteOut(BaseModel):
    id: str
    full_name: str
    relation: str = Field(description="self | parent")
    birth_date: date
    age: int
    member_club: str | None
    disciplines: list[str]
    photo_url: str | None


class TrainingActionOut(BaseModel):
    label: str
    href: str
    hint: str
    done: bool = Field(description="Said already; the page of `href` takes it back")


class ContactWayOut(BaseModel):
    way: str = Field(description="phone | viber | whatsapp | telegram | email | in_app")
    href: str


class CoachContactOut(BaseModel):
    name: str
    phone: str
    ways: list[ContactWayOut] = Field(description="In the coach's order, the best first")


class NextTrainingOut(BaseModel):
    day: date
    starts_at: str
    ends_at: str
    title: str
    place: str
    coach: str
    off: bool = Field(description="It does not take place then: cancelled or moved")
    state: str = Field(description="In words; empty: as planned")
    tone: str
    note: str
    key: str = Field(description="Of a group's training: what an absence notice names")
    action: TrainingActionOut | None = Field(description="What can be done about it")
    contact: CoachContactOut | None = Field(
        description="The coach of the group or of the private training, when the coach agreed "
        "to be shown to families; never for an athlete under 18 with an account of their own"
    )


class BriefOut(BaseModel):
    text: str
    tone: str = Field(description="danger | warning | accent | muted")
    href: str = Field(description="The page of the cabinet it is about")


class CabinetSummaryOut(BaseModel):
    trainings: list[NextTrainingOut] = Field(
        description="The next one with the others of its day; before them, those that are off"
    )
    lines: list[BriefOut]
    sections: list[str] = Field(description="Pages with cards: see /cards/{section}")


class CabinetCardOut(BaseModel):
    key: str
    title: str
    data: dict[str, Any]


class LinkOut(BaseModel):
    id: str
    user_id: str
    display_name: str
    relation: str
    valid: bool = Field(description="false: a parent's access to an athlete who is 18 already")
    since: datetime


class WaitingOut(BaseModel):
    id: str
    display_name: str | None
    relation: str
    state: str = Field(
        description="pending | expired | void (the link opens nothing any more: the "
        "athlete grew out of this access, or the inviter may not invite now)"
    )
    expires_at: datetime


class CandidateOut(BaseModel):
    user_id: str
    display_name: str
    username: str
    relations: list[str] = Field(
        description="As whom the account can be linked: self, parent. An account that "
        "is a parent's is not offered as the own account of an athlete under 18"
    )


class AccountOut(BaseModel):
    relations: list[str] = Field(
        description="Who can be invited now: self, parent. Without self when the athlete "
        "has an own account already: there is one at most"
    )
    links: list[LinkOut]
    invitations: list[WaitingOut]
    candidates: list[CandidateOut] = Field(
        description="Existing accounts of athletes and parents that can be given this "
        "cabinet too; empty for those who cannot give access"
    )


class LinkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(description="An account from `candidates`")
    relation: str = Field(description="self | parent")


class InviteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    relation: str = Field(description="self (the athlete, from 15) | parent (until 18)")
    display_name: str | None = Field(default=None, description="The name of the invited person")


class InvitationCreatedOut(WaitingOut):
    url: str
    local_only: bool


class OwnChangeOut(BaseModel):
    id: str
    status: str = Field(description="pending | approved | rejected")
    fields: dict[str, str | None] = Field(description="The values asked for, by field")
    requested_at: datetime
    decided_at: datetime | None
    decision_note: str | None


class OwnDataIn(BaseModel):
    """A field given is the wish for that field; a field left out keeps what was asked
    before (or the record, when nothing was asked)."""

    model_config = ConfigDict(extra="forbid")

    last_name: str | None = None
    first_name: str | None = None
    patronymic: str | None = None
    phone: str | None = None
    email: str | None = None
    contact_ways: list[str] | None = Field(default=None, description=WAYS_HELP)
    address: str | None = None
    emergency_name: str | None = None
    emergency_relationship: str | None = None
    emergency_phone: str | None = None
    parents: list[ParentIn] | None = Field(
        default=None,
        description="Parents / guardians, at most two: the whole list replaces the current "
        "one; [] asks to remove them all; null changes nothing. The coach's confirmation "
        "mark is not part of it.",
    )
