"""API schemas of the messages module."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class MessageOut(BaseModel):
    id: str
    athlete_id: str
    author_name: str
    from_staff: bool = Field(description="true: written by the club; false: from the cabinet")
    body: str
    created_at: datetime


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: str = Field(description="Plain text, up to 2000 characters")


class ThreadOut(BaseModel):
    athlete_id: str
    athlete_name: str
    unread: int = Field(description="Messages from the cabinet the caller has not opened")
    last: MessageOut


class AnnouncementOut(BaseModel):
    id: str
    title: str
    body: str
    audience: str = Field(description="all | club | group (or another audience kind)")
    audience_id: str | None
    author_name: str
    is_active: bool
    created_at: datetime


class AnnouncementIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    body: str
    target: str = Field(description='"all" (administrators) or "<kind>:<id>", e.g. "group:01H..."')


class AudienceOptionOut(BaseModel):
    target: str
    name: str


class AudienceOut(BaseModel):
    kind: str
    options: list[AudienceOptionOut]
