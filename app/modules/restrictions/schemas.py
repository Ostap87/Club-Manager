"""API schemas for athlete restrictions."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict, Field


class RestrictionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, description="What it is: knee sprain, after flu")
    level: str | None = Field(default=None, description="limited | no_training")
    since: str | None = Field(default=None, description="ISO date; default: today")
    until: str | None = Field(default=None, description="ISO date of the last day; optional")
    closed_on: str | None = Field(default=None, description="ISO date the athlete came back")
    note: str | None = None


class RestrictionOut(BaseModel):
    id: str
    athlete_id: str
    title: str
    level: str
    since: date
    until: date | None
    closed_on: date | None
    note: str | None
    active: bool


class ActiveRestrictionOut(RestrictionOut):
    athlete_name: str
