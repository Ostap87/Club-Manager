"""API schemas of «Потребує уваги»."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, Field


class AttentionOut(BaseModel):
    source: str = Field(description="The kind of the item, e.g. membership.debt")
    source_label: str
    key: str = Field(description="What the item is about, unique within its source")
    occurrence: str = Field(description="Fingerprint of the cause as it is now")
    state: str = Field(description="open | snoozed | resolved: the caller's own decision")
    until: date | None = Field(description="The day a postponed item is shown again")
    title: str
    subject: str
    detail: str
    due: date | None
    since: date | None
    tone: str = Field(description="danger | warning")
    href: str = Field(description="The page to act on; empty when the caller cannot open it")
    action: str = Field(description="The words of the button")
    athlete_id: str | None = Field(
        default=None, description="The athlete the item is about, when it is about one"
    )


class AttentionListOut(BaseModel):
    items: list[AttentionOut]
    counts: dict[str, int] = Field(description="open, snoozed, resolved: over all sources")
    failed: list[str] = Field(description="Sources that could not answer just now")


class ItemIn(BaseModel):
    source: str = Field(max_length=64)
    key: str = Field(max_length=120)


class DecisionIn(ItemIn):
    occurrence: str | None = Field(
        default=None,
        max_length=32,
        description="As it was read; refused with 422 when the item has changed since",
    )


class SnoozeIn(DecisionIn):
    until: date = Field(description="From tomorrow, at most a year ahead")
