"""Domain events published by the insurance module."""

from __future__ import annotations

from dataclasses import dataclass

from app.core.events.bus import DomainEvent


@dataclass(frozen=True, kw_only=True)
class PolicyUploadDecided(DomainEvent):
    """The staff confirmed or declined a photo sent from the personal cabinet."""

    upload_id: str
