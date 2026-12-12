"""API schemas for insurance policies."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict, Field


class InsuranceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str | None = None
    policy_number: str | None = None
    valid_from: str | None = Field(default=None, description="ISO date")
    valid_until: str | None = Field(
        default=None, description="ISO date; defaults to the tournament's last day"
    )
    tournament_id: str | None = Field(
        default=None, description="Set when the policy was bought for one competition"
    )
    notes: str | None = None


class InsuranceOut(BaseModel):
    id: str
    athlete_id: str
    provider: str
    policy_number: str | None
    valid_from: date | None
    valid_until: date
    tournament_id: str | None
    notes: str | None
    status: str = Field(description="valid | expiring | expired | upcoming")
    has_scan: bool
