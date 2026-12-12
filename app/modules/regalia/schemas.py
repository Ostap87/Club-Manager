"""API schemas for regalia records."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict, Field


class RankAwardIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rank_id: str | None = Field(default=None, description="Rank id from GET /api/v1/ranks")
    stripes: int | str | None = None
    awarded_on: str | None = Field(default=None, description="ISO date")
    discipline_id: str | None = None
    federation_id: str | None = None
    awarded_by: str | None = None
    certificate_no: str | None = None
    notes: str | None = None


class RankAwardOut(BaseModel):
    id: str
    athlete_id: str
    rank_id: str
    rank: str
    scale: str
    stripes: int
    awarded_on: date
    discipline_id: str | None
    federation_id: str | None
    awarded_by: str | None
    certificate_no: str | None
    notes: str | None


class TitleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str | None = Field(default=None, description="title | other")
    name: str | None = None
    discipline_id: str | None = None
    awarded_on: str | None = Field(default=None, description="ISO date")
    issuer: str | None = None
    notes: str | None = None


class TitleOut(BaseModel):
    id: str
    athlete_id: str
    kind: str
    name: str
    discipline_id: str | None
    awarded_on: date | None
    issuer: str | None
    notes: str | None


class CurrentRankOut(BaseModel):
    rank_id: str
    rank: str
    scale: str
    stripes: int
    since: date
    stripe_since: date | None
    discipline_id: str | None
