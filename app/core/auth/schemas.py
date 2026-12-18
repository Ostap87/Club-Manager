from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)


class ClubOut(BaseModel):
    id: str
    name: str


class MeOut(BaseModel):
    id: str
    username: str
    display_name: str
    email: str | None = None
    # The access tier (admin, coach or athlete); club_role is the role itself.
    role: str
    club_role: str | None = None
    club: ClubOut
    must_change_password: bool
    csrf_token: str
    permissions: dict[str, str]
    modules: list[str]
    # Interface elements the administrator hid from this user (Settings -> Interface).
    hidden_ui: list[str] = []


class PasswordChangeIn(BaseModel):
    current_password: str
    new_password: str


class ErrorOut(BaseModel):
    detail: str
    errors: list[str] = []


class SessionOut(BaseModel):
    """One device the user is signed in on."""

    id: str
    device: str
    ip: str | None
    created_at: datetime
    last_seen_at: datetime
    current: bool
