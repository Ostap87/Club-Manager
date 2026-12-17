"""JSON shapes of ``/api/v1/trials``."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.modules.trials.public import COMMENT_MAX
from app.modules.trials.service import EMAIL_MAX, NAME_MAX, NOTE_MAX, PARENT_NAME_MAX

ManualStatus = Literal["requested", "scheduled", "attended", "no_show", "declined"]


class PersonIn(BaseModel):
    """A new person: the athlete is created by the athletes module."""

    first_name: str = Field(max_length=NAME_MAX)
    last_name: str = Field(max_length=NAME_MAX)
    birth_date: date
    phone: str | None = Field(default=None, max_length=32)
    email: str | None = Field(default=None, max_length=EMAIL_MAX)
    parent_name: str | None = Field(default=None, max_length=PARENT_NAME_MAX)
    parent_phone: str | None = Field(default=None, max_length=32)
    member_club_id: str | None = Field(default=None, max_length=26)


class TrialIn(BaseModel):
    """Either ``athlete_id`` of an athlete of the club or ``person``."""

    athlete_id: str | None = Field(default=None, max_length=26)
    person: PersonIn | None = None
    group_id: str | None = Field(default=None, max_length=26)
    trial_date: date | None = None
    trial_time: str | None = Field(default=None, max_length=8, examples=["18:30"])
    first_contact_on: date | None = None
    note: str | None = Field(default=None, max_length=NOTE_MAX)


class TrialPatch(BaseModel):
    """Only the fields sent are changed. ``converted`` is set by the program."""

    status: ManualStatus | None = None
    group_id: str | None = Field(default=None, max_length=26)
    trial_date: date | None = None
    trial_time: str | None = Field(default=None, max_length=8)
    note: str | None = Field(default=None, max_length=NOTE_MAX)


class TrialOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    athlete_id: str
    athlete_name: str
    member_club_id: str | None
    group_id: str | None
    trial_date: date | None
    trial_time: str | None
    source: str
    first_contact_on: date
    status: str
    price: Decimal
    currency: str
    note: str | None
    possible_duplicate: bool
    newcomer: bool
    # What the person typed into the form, when it was attached to an existing athlete;
    # only for those who may read contacts.
    request_data: dict[str, Any] | None = None
    created_at: datetime


class StatsOut(BaseModel):
    date_from: date
    date_to: date
    member_club_id: str | None
    requests: int
    newcomers: int
    held: int
    no_shows: int
    # None while memberships are off for the club (nothing can be said).
    converted: int | None
    conversion_rate: float | None
    median_days_to_membership: float | None


class LinkIn(BaseModel):
    member_club_id: str | None = Field(default=None, max_length=26)
    replace: bool = False


class LinkOut(BaseModel):
    id: str
    member_club_id: str | None
    url: str
    is_active: bool
    # Active but no longer opens (see ``LinkRow.stale``): only switching off is left.
    stale: bool = False


class GroupTimeOut(BaseModel):
    weekdays: list[int]
    starts_at: str
    ends_at: str


class PublicGroupOut(BaseModel):
    id: str
    name: str
    times: list[GroupTimeOut]


class PublicFormOut(BaseModel):
    """What the form shows; ``csrf_token`` goes back as the ``X-CSRF-Token`` header with
    the cookie this answer sets."""

    club: str
    member_club: str
    groups: list[PublicGroupOut]
    privacy_url: str
    csrf_token: str


class PublicRequestIn(BaseModel):
    first_name: str = Field(max_length=NAME_MAX)
    last_name: str = Field(max_length=NAME_MAX)
    birth_date: str = Field(max_length=10, examples=["2014-05-20"])
    phone: str = Field(max_length=32)
    email: str | None = Field(default=None, max_length=EMAIL_MAX)
    parent_name: str | None = Field(default=None, max_length=PARENT_NAME_MAX)
    parent_phone: str | None = Field(default=None, max_length=32)
    group_id: str | None = Field(default=None, max_length=26)
    preferred_date: str | None = Field(default=None, max_length=10)
    comment: str | None = Field(default=None, max_length=COMMENT_MAX)
    consent: bool = False
    # Leave empty: it is the hidden field of the web form.
    website: str | None = Field(default=None, max_length=200)


class PublicAcceptedOut(BaseModel):
    """The same answer for a new person and for one the club already knows."""

    status: Literal["accepted"] = "accepted"
