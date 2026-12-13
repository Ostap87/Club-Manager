"""API schemas for helpers and list shares."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class HelperIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    first_name: str | None = None
    last_name: str | None = None
    phone: str | None = None
    telegram: str | None = Field(default=None, description="@username or username")
    email: str | None = None
    areas: list[str] | None = Field(
        default=None,
        description=(
            "Codes: competitions, transport, purchases, orders, media, finance, venue, it, "
            "security, medical, other"
        ),
    )
    notes: str | None = None
    organization: str | None = Field(default=None, description="Venue or company")
    position: str | None = Field(default=None, description="What the person is responsible for")
    place: str | None = Field(default=None, description="Address or room")
    is_active: bool | None = None
    athlete_id: str | None = Field(default=None, description="Athlete of the same club")


class HelperCreate(HelperIn):
    owner_user_id: str | None = Field(
        default=None,
        description="Add to a list shared with you at the write level; defaults to your own",
    )


class HelperOut(BaseModel):
    id: str
    owner_user_id: str
    first_name: str
    last_name: str | None
    phone: str | None
    telegram: str | None
    email: str | None
    areas: list[str]
    notes: str | None
    organization: str | None = None
    position: str | None = None
    place: str | None = None
    is_active: bool
    athlete_id: str | None
    archived: bool
    can_edit: bool
    created_at: datetime | None
    updated_at: datetime | None


class ShareIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    grantee_user_id: str
    level: str = Field(default="read", description="read | write")


class ShareOut(BaseModel):
    id: str
    owner_user_id: str
    grantee_user_id: str
    grantee_name: str
    level: str
    created_at: datetime | None


class IncomingShareOut(BaseModel):
    owner_user_id: str
    owner_name: str
    level: str
    helpers: list[HelperOut]
