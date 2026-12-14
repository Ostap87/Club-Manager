"""Domain events of the shop module (ids only, no personal data)."""

from __future__ import annotations

from dataclasses import dataclass

from app.core.events.bus import DomainEvent


@dataclass(frozen=True, kw_only=True)
class OrderRequested(DomainEvent):
    order_id: str
    item_id: str | None
    athlete_id: str | None
