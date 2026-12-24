"""Domain events of the shop module (ids only, no personal data)."""

from __future__ import annotations

from dataclasses import dataclass

from app.core.events.bus import DomainEvent


@dataclass(frozen=True, kw_only=True)
class OrderRequested(DomainEvent):
    """An order was made; of several things ordered together, one event with the first."""

    order_id: str
    item_id: str | None
    athlete_id: str | None


@dataclass(frozen=True, kw_only=True)
class OrdersReady(DomainEvent):
    """These things were put aside for an athlete at one go and can be picked up."""

    order_ids: tuple[str, ...]
    athlete_id: str
