"""Domain events published by the attendance module."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from app.core.events.bus import DomainEvent


@dataclass(frozen=True, kw_only=True)
class AttendanceRecorded(DomainEvent):
    """A session's marks were saved (dispatched after commit)."""

    session_id: str
    member_club_id: str
    date: date
    present_ids: tuple[str, ...]
