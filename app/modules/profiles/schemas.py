"""Pydantic schemas of the profiles API."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict, Field


class ProfileIn(BaseModel):
    """Own profile update (PATCH): absent fields keep their values."""

    model_config = ConfigDict(extra="forbid")

    bio: str | None = Field(default=None, max_length=2000)
    hobbies: str | None = Field(default=None, max_length=500)
    phone: str | None = Field(default=None, max_length=40)
    public_email: str | None = Field(default=None, max_length=254)
    birth_date: date | None = None
    contact_ways: list[str] | None = Field(
        default=None,
        description="How it is convenient to reach the person, the best first, at most three "
        "of: phone, viber, whatsapp, telegram, email, in_app. A way whose number or address is "
        "empty is dropped.",
    )
    preferred_channel: str | None = Field(
        default=None,
        deprecated=True,
        description="The first of `contact_ways`; given alone, it is put first.",
    )
    telegram_username: str | None = Field(default=None, max_length=40)
    shown_to_families: bool | None = Field(
        default=None,
        description="The coach agrees that the parents and the adult athletes of the own groups "
        "and private trainings see the name, the phone and `contact_ways`. Needs a phone; "
        "nothing else of the profile is shown.",
    )


class ProfileOut(BaseModel):
    user_id: str
    display_name: str
    username: str | None = None
    bio: str | None = None
    hobbies: str | None = None
    phone: str | None = None
    public_email: str | None = None
    birth_date: date | None = None
    contact_ways: list[str] = []
    preferred_channel: str | None = Field(default=None, deprecated=True)
    telegram_username: str | None = None
    shown_to_families: bool | None = Field(
        default=None, description="Of the own profile only; null for other people's."
    )
    photo_url: str | None = None
    thumb_url: str | None = None


class AssignmentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str | None = None
    member_club_id: str | None = None
    disciplines: list[str] | None = None
    groups: list[str] | None = None
    since: date | None = None
    until: date | None = None
    note: str | None = Field(default=None, max_length=500)


class NamedRef(BaseModel):
    id: str
    name: str


class AssignmentOut(BaseModel):
    id: str
    user_id: str
    user_name: str
    member_club: NamedRef
    disciplines: list[NamedRef]
    groups: list[str]
    since: date
    until: date | None
    note: str | None
    is_current: bool
    deleted: bool = False


class CoachContactStateOut(BaseModel):
    user_id: str
    display_name: str
    state: str = Field(description="shown | unconfirmed | no_phone")


class CoachCardOut(BaseModel):
    user_id: str
    display_name: str
    is_current: bool
    since: date | None
    until: date | None
    disciplines: list[NamedRef]
    groups: list[str]
    clubs: list[NamedRef]
    thumb_url: str | None = None


class CoachDetailOut(CoachCardOut):
    bio: str | None = None
    hobbies: str | None = None
    # Contact details only when the viewer may read other users' profiles.
    phone: str | None = None
    public_email: str | None = None
    telegram_username: str | None = None
    contact_ways: list[str] = []
    current: list[AssignmentOut]
    past: list[AssignmentOut]
    athlete_counts: dict[str, int]
