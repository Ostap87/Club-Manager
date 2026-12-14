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


class GradingRowOut(BaseModel):
    """An athlete's next promotion and how far along they are.

    ``next_kind``: ``stripe`` (counted from the last promotion) or ``belt`` (counted from
    the day the current belt was awarded). ``trainings`` is null when attendance is not
    available to the caller; then only the time decides. ``state``: ``ready``, ``soon``
    (at least 80% of every requirement) or ``early``.
    """

    athlete_id: str
    athlete_name: str
    rank_id: str
    rank: str
    stripes: int
    belt_since: date
    last_promotion: date
    next_kind: str
    next_rank_id: str
    next_rank: str
    next_stripes: int
    counted_from: date
    months: int
    months_needed: int
    trainings: int | None
    trainings_needed: int
    state: str


class BeltRuleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rank_id: str
    months: int | None = Field(default=None, description="Empty: the common belt rule")
    trainings: int | None = None


class GradingRulesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stripe_months: int | None = None
    stripe_trainings: int | None = None
    belt_months: int | None = None
    belt_trainings: int | None = None
    belts: list[BeltRuleIn] = []


class BeltRuleOut(BaseModel):
    rank_id: str
    rank: str
    scale: str
    months: int
    trainings: int
    own: bool = Field(description="False: the common belt rule applies")


class GradingRulesOut(BaseModel):
    """Months and attended trainings expected before the next stripe and the next belt."""

    stripe_months: int
    stripe_trainings: int
    belt_months: int
    belt_trainings: int
    belts: list[BeltRuleOut]
