"""API schemas for tournaments, registrations and results."""

from __future__ import annotations

from datetime import date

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
    registrations: int = 0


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
