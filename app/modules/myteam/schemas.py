"""API schemas of "Моя команда"."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class AppointeeOut(BaseModel):
    id: str
    display_name: str
    username: str
    role: str = Field(description="head_coach, coach or assistant")
    is_active: bool
    manageable: bool = Field(
        description="The coach may narrow and remove the person: he appointed them and "
        "their role is still one he appoints"
    )
    narrowed: list[str] = Field(description="Resources with the person's own level")


class WaitingOut(BaseModel):
    id: str
    role: str
    display_name: str | None
    state: str = Field(description="pending or expired")
    expires_at: datetime
    can_manage: bool = Field(True, description="May renew or revoke it now")


class TeamOut(BaseModel):
    roles: list[str] = Field(description="The roles the coach may appoint")
    can_manage: bool
    people: list[AppointeeOut]
    invitations: list[WaitingOut]


class TeamInviteIn(BaseModel):
    role: str = Field(description="coach (a head coach only) or assistant")
    display_name: str | None = Field(default=None, max_length=200)


class TeamInvitationOut(WaitingOut):
    url: str = Field(description="The one-time link: shown once, give it to the person")
    local_only: bool


class LevelOut(BaseModel):
    resource: str
    level: str
    cap: str = Field(description="The widest level the coach may give")
    own: bool


class TeamLevelIn(BaseModel):
    resource: str
    level: str


class TeamLevelSetOut(BaseModel):
    level: str


class RemovedOut(BaseModel):
    id: str
    is_active: bool
