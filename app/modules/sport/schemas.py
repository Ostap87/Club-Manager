"""JSON API schemas for sport reference data and federation memberships."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class FederationOut(BaseModel):
    id: str
    code: str | None
    name: str
    short_name: str
    scope: str
    disciplines: list[str] = Field(description="Discipline codes")
    rank_scales: list[str] = Field(default_factory=list, description="Rank scales; empty = any")
    url: str | None
    is_active: bool


class RankOut(BaseModel):
    id: str
    scale: str
    code: str | None
    name: str
    short_name: str | None
    color: str
    max_stripes: int
    is_active: bool


class WeightCategoryOut(BaseModel):
    id: str
    discipline_id: str | None
    federation_id: str | None
    name: str
    sex: str | None
    age_group: str | None
    attire: str | None
    min_kg: Decimal | None
    max_kg: Decimal | None


class MembershipIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    federation_id: str | None = None
    discipline_id: str | None = None
    weight_category_id: str | None = None
    season: int | str | None = None
    member_number: str | None = None
    fee_paid: bool | None = None
    fee_paid_on: str | None = Field(default=None, description="ISO date")
    fee_amount: str | None = None
    valid_until: str | None = Field(default=None, description="ISO date")
    notes: str | None = None


class MembershipOut(BaseModel):
    id: str
    athlete_id: str
    federation_id: str
    federation: str
    discipline_id: str | None = None
    weight_category_id: str | None = None
    season: int
    member_number: str | None
    fee_paid: bool
    fee_paid_on: date | None
    fee_amount: Decimal | None
    valid_until: date | None
    fee_state: str = Field(description="paid | unpaid | expired")
    notes: str | None
