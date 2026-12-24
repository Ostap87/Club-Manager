"""API schemas for tournaments, registrations and results."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class TournamentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    starts_on: str | None = Field(default=None, description="ISO date")
    ends_on: str | None = Field(default=None, description="ISO date, optional")
    location: str | None = None
    organizer: str | None = None
    federation_id: str | None = None
    level: str | None = Field(
        default=None, description="club | regional | national | international"
    )
    registration_deadline: str | None = Field(default=None, description="ISO date")
    url: str | None = None
    notes: str | None = None
    member_club_id: str | None = Field(
        default=None, description="Whose tournament it is; empty: for every member club"
    )
    hidden: bool = Field(default=False, description="Not shown in the personal cabinets")


class TournamentOut(BaseModel):
    id: str
    name: str
    starts_on: date
    ends_on: date | None
    location: str | None
    organizer: str | None
    federation_id: str | None
    level: str
    registration_deadline: date | None
    url: str | None
    notes: str | None
    member_club_id: str | None
    hidden: bool
    registrations: int | None = 0  # None: the caller may not read who takes part


class RegistrationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tournament_id: str | None = None
    discipline_id: str | None = None
    weight_class: str | None = None
    age_category: str | None = None
    status: str | None = Field(default=None, description="registered | confirmed | withdrawn")
    notes: str | None = None


class RegistrationOut(BaseModel):
    id: str
    athlete_id: str
    tournament_id: str
    tournament: str
    starts_on: date
    discipline_id: str | None
    weight_class: str | None
    age_category: str | None
    status: str
    notes: str | None
    warnings: list[str] = []


class WeightCheckOut(BaseModel):
    """The latest weigh-in of an entered athlete against the limit of their weight class.

    ``state``: ``ok``, ``over`` (above the limit), ``far`` (above by more than 5% of the
    body weight), ``under`` (below the class), ``no_weight`` (never weighed),
    ``no_limit`` (the class does not say a limit), ``no_class``. ``diff_kg`` is the
    distance to the upper limit (positive: above it), for ``under`` to the lower one.
    """

    registration_id: str
    athlete_id: str
    athlete_name: str
    weight_class: str | None
    limit_min_kg: Decimal | None
    limit_max_kg: Decimal | None
    weight_kg: Decimal | None
    measured_on: date | None
    diff_kg: Decimal | None
    state: str
    stale: bool
    days_left: int


class ResultIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tournament_id: str | None = Field(
        default=None, description="Optional; name, date and location default from it"
    )
    event_name: str | None = None
    event_date: str | None = Field(default=None, description="ISO date")
    location: str | None = None
    discipline_id: str | None = None
    weight_class: str | None = None
    age_category: str | None = None
    rank_id: str | None = Field(default=None, description="Belt / level at the time")
    place: int | str | None = Field(default=None, description="1, 2, 3 or 0 (participated)")
    fights: int | str | None = None
    wins: int | str | None = None
    losses: int | str | None = None
    wins_submission: int | str | None = None
    wins_points: int | str | None = None
    wins_ko: int | str | None = None
    notes: str | None = None


class ResultOut(BaseModel):
    id: str
    athlete_id: str
    tournament_id: str | None
    event_name: str
    event_date: date
    location: str | None
    discipline_id: str | None
    weight_class: str | None
    age_category: str | None
    rank_id: str | None
    place: int
    fights: int
    wins: int
    losses: int
    wins_submission: int
    wins_points: int
    wins_ko: int
    age_at_event: int | None
    notes: str | None


class CabinetTournamentOut(BaseModel):
    """A coming tournament as a personal cabinet shows it: nothing about participants."""

    id: str
    name: str
    starts_on: date
    ends_on: date | None
    location: str | None
    registration_deadline: date | None
    member_club: str | None = Field(description="Empty: for every member club")
    entered: bool = Field(description="The athlete is entered")
    request: str | None = Field(
        description="The request to take part: pending, declined (lately), accepted"
    )
    may_ask: bool = Field(description="A request may be sent now")


class FollowedClubOut(BaseModel):
    id: str
    name: str
    followed: bool


class FollowIn(BaseModel):
    club_ids: list[str] = Field(max_length=500)


class RequestIn(BaseModel):
    note: str | None = Field(default=None, max_length=1000)


class MyRequestOut(BaseModel):
    """A request to take part, as the family sees it."""

    tournament_id: str
    status: str  # pending | accepted | declined
    note: str | None
    created_at: datetime
    decision_note: str | None


class TournamentRequestOut(BaseModel):
    """A request that waits for the staff."""

    id: str
    athlete_id: str
    athlete_name: str
    tournament_id: str
    tournament: str
    starts_on: date
    author_name: str
    note: str | None
    created_at: datetime
    can_approve: bool = Field(
        description="False: the tournament is hidden from the family or the athlete left"
    )


class RequestApproveIn(BaseModel):
    discipline_id: str | None = None
    weight_class: str | None = None
    age_category: str | None = None


class RequestDeclineIn(BaseModel):
    note: str = Field(max_length=1000)
