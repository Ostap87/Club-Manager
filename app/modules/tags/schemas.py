"""API schemas for tags."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class TagIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(None, description="Up to 40 characters, unique in the club")
    color: str | None = None
    sort_order: int | None = None
    is_active: bool | None = None


class TagOut(BaseModel):
    id: str
    name: str
    color: str
    sort_order: int
    is_active: bool
