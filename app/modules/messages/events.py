"""Domain events of the messages module (ids only, no text)."""

from __future__ import annotations

from dataclasses import dataclass

from app.core.events.bus import DomainEvent


@dataclass(frozen=True, kw_only=True)
class MessageSent(DomainEvent):
    message_id: str
    athlete_id: str
    from_staff: bool


@dataclass(frozen=True, kw_only=True)
class AnnouncementPublished(DomainEvent):
    announcement_id: str
