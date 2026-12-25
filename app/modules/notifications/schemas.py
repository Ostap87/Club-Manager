"""Pydantic schemas of the notifications API."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    kind: str
    title: str
    body: str
    link: str | None
    created_at: datetime
    read_at: datetime | None


class CountOut(BaseModel):
    count: int


class PrefIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kinds: list[str] | None = None
    channels: list[str] | None = None
    email: str | None = Field(default=None, max_length=254)


class PrefOut(BaseModel):
    kinds: list[str]
    channels: list[str]
    email: str | None
    telegram_linked: bool
    telegram_linked_at: datetime | None


class LinkIn(BaseModel):
    # The chat will get password reset links: the account's password confirms it.
    current_password: str = Field(max_length=1024)


class LinkOut(BaseModel):
    code: str
    expires_at: datetime
    command: str
    bot_url: str | None


class RuleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=120)
    kind: str | None = None
    days_before: int | None = None
    send_time: str | None = None
    enabled: bool | None = None
    member_club_id: str | None = None
    discipline_id: str | None = None
    custom_text: str | None = Field(default=None, max_length=500)
    custom_date: date | None = None
    destination_ids: list[str] | None = None
    user_ids: list[str] | None = None
    emails: list[str] | None = None
    to_cabinets: bool | None = None
    # Only when a rule about debts is created enabled or switched on: also the debts whose
    # reminder day is over. 409 ``missed_debts`` tells how many ``people`` (at least) would
    # get how many ``reminders``; the same call with ``confirm: true`` accepts it.
    include_missed: bool | None = None
    confirm: bool | None = None


class RuleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    kind: str
    days_before: int
    send_time: str
    enabled: bool
    member_club_id: str | None
    discipline_id: str | None
    custom_text: str | None
    custom_date: date | None
    destination_ids: list[str]
    user_ids: list[str]
    emails: list[str]
    to_cabinets: bool = False
    # membership_debt: reminds of the debts whose reminder day is this one or later.
    effective_from: date | None = None
    deleted: bool = False


class DestinationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=120)
    kind: str | None = None
    address: str | None = Field(default=None, max_length=254)
    member_club_id: str | None = None
    is_active: bool | None = None


class DestinationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    kind: str
    address: str
    member_club_id: str | None
    is_active: bool
    deleted: bool = False


class DeliveryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    rule_id: str | None
    kind: str
    channel: str
    recipient: str
    status: str
    attempts: int
    last_error: str | None
    next_attempt_at: datetime | None
    sent_at: datetime | None
    created_at: datetime


class StatusOut(BaseModel):
    """Configuration state of the channels (never the secrets themselves)."""

    telegram_configured: bool
    smtp_configured: bool
    dry_run: bool
    public_url_set: bool
    deliveries: dict[str, int]


class UpcomingItem(BaseModel):
    kind: str
    on: date
    days: int
    title: str
    href: str


class UpcomingOut(BaseModel):
    events: list[UpcomingItem]
    failed: int | None
    unread: int
