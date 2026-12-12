"""Domain events published by the notifications module."""

from __future__ import annotations

from dataclasses import dataclass

from app.core.events.bus import DomainEvent


@dataclass(frozen=True, kw_only=True)
class NotificationSent(DomainEvent):
    """A delivery reached its channel (Telegram, e-mail, in-app or the log in dry run)."""

    delivery_id: str
    channel: str
    kind: str
    rule_id: str | None
