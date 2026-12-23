"""Domain events of the absence module (ids only: the reason stays in the record)."""

from __future__ import annotations

from dataclasses import dataclass

from app.core.events.bus import DomainEvent


@dataclass(frozen=True, kw_only=True)
class AbsenceReported(DomainEvent):
    """An athlete will not come to a training, or for some days."""

    notice_id: str
    athlete_id: str


@dataclass(frozen=True, kw_only=True)
class AbsenceWithdrawn(DomainEvent):
    """The notice was taken back: the athlete comes after all."""

    notice_id: str
    athlete_id: str
