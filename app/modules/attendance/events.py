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


@dataclass(frozen=True, kw_only=True)
class AttendanceScanned(DomainEvent):
    """An athlete's QR code was scanned at the entrance (dispatched after commit),
    whatever came of it: by a device (``device_id``) or by a person (``actor_id``).
    ``result`` is one of ``app.modules.attendance.qr.RESULTS``:
    "marked" (a present mark was written), "already", "no_training", "other_club",
    "inactive", "unknown", "by_coach" (the coach has set another status on the sheet),
    "cancelled" and "moved" (the training of this hour does not take place then).
    Ids only: ``athlete_id`` is None for a code nobody has, and
    ``session_id`` is the training the scan was counted for (or was already counted
    for). ``notice``: the device told the athlete to see the coach."""

    member_club_id: str
    result: str
    device_id: str | None = None
    athlete_id: str | None = None
    session_id: str | None = None
    notice: bool = False
