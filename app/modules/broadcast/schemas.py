"""API schemas of the broadcasts."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class SelectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    groups: list[str] = Field(default_factory=list, description="Ids of training groups")
    athletes: list[str] = Field(default_factory=list, description="Ids of athletes")
    tournaments: list[str] = Field(
        default_factory=list, description="Ids of tournaments: everybody entered"
    )
    segments: list[str] = Field(
        default_factory=list,
        description='"all", "debtors" (needs the right to payments), "medical" (certificates '
        "that expire within 30 days; needs the right to certificates)",
    )


class BroadcastIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(description="Subject, up to 150 characters")
    text: str = Field(
        description="Up to 3500 characters; the placeholders are listed in /broadcasts/options"
    )
    selection: SelectionIn
    audience: str = Field(
        default="family",
        description='"athletes" or "family" (the parents of minors too). Under 15 the '
        "parents are always told instead of the athlete",
    )
    about_money: bool = Field(
        default=False,
        description="A minor's message goes to the parents only; always on with debtors",
    )
    channels: list[str] = Field(
        default_factory=lambda: ["telegram", "email", "in_app"],
        description="In the order of preference: the first one a person has is used, the "
        "next ones are the fallback",
    )
    text_date: date | None = Field(default=None, description="The date the text names")
    scheduled_at: str | None = Field(
        default=None,
        description="YYYY-MM-DDTHH:MM by the club's clock; empty: on confirmation",
    )
    message_type: str = "text"
    payload: dict[str, Any] = Field(default_factory=dict)


class BroadcastOut(BaseModel):
    id: str
    title: str
    text: str
    status: str = Field(description="draft | scheduled | sending | done | cancelled")
    reason: str | None = Field(description="Cancelled by the server: missed | no_rights | too_late")
    message_type: str
    payload: dict[str, Any] = Field(description="The own data of the kind of message (a poll)")
    selection: SelectionIn
    audience: str
    about_money: bool
    channels: list[str]
    text_date: date | None
    scheduled_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    sender: str | None = Field(description="Who confirmed it (the author of a draft)")
    counts: dict[str, int] = Field(description="Recipients by their status")


class BroadcastPage(BaseModel):
    total: int
    items: list[BroadcastOut]


class PersonOut(BaseModel):
    athletes: list[str]
    relation: str = Field(description="self | parent")


class PreviewOut(BaseModel):
    recipients: int
    reachable: int
    athletes: int
    by_channel: dict[str, int]
    missing: list[PersonOut] = Field(description="Those with none of the channels")
    without_group: int
    sample_title: str | None
    sample_text: str | None
    quiet_until: datetime | None = Field(
        description="Telegram and e-mail wait for the end of the quiet hours"
    )
    fingerprint: str = Field(description="Send it with the confirmation")


class ConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fingerprint: str = Field(description="From the check: what is confirmed is what was seen")


class RetryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    unconfirmed: bool = Field(
        default=False, description="Also those who may have received it already"
    )


class RecipientOut(BaseModel):
    id: str
    athletes: list[str]
    athlete_ids: list[str]
    relation: str
    channel: str | None
    status: str = Field(
        description="pending | sent | failed | no_channel | unconfirmed | cancelled"
    )
    sent_at: datetime | None
    next_attempt_at: datetime | None


class RecipientsOut(BaseModel):
    visible: bool = Field(description="false: the list is about money or health")
    hidden: int = Field(description="Recipients about athletes the caller does not see")
    items: list[RecipientOut]


class OptionOut(BaseModel):
    id: str
    name: str
    people: int | None = None


class OptionsOut(BaseModel):
    groups: list[OptionOut]
    tournaments: list[OptionOut]
    segments: list[OptionOut]
    channels: list[str]
    placeholders: list[str]
    message_types: list[str]
