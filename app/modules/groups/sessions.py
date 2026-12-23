"""The trainings of a group by date: the weekly slots with the changes of single
trainings applied (cancelled, moved, a substitute).

Everything that shows or checks a training of a day goes through ``expand``: the
schedule, the coach's day, the attendance sheet, a QR scan, the cabinets. This file
knows nothing about permissions and needs no viewer: only a session and the club.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.orm import InstrumentedAttribute, Session

from app.core.events.bus import DomainEvent
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.groups.models import (
    TrainingGroup,
    TrainingGroupMember,
    TrainingSessionChange,
    TrainingSlot,
)

# TrainingSessionChange.kind
CANCELLED, MOVED, SUBSTITUTE = "cancelled", "moved", "substitute"
KINDS = (CANCELLED, MOVED, SUBSTITUTE)
# Occurrence.state: also "cancelled", "moved" (the same day, another time or place) and
# "substitute"
PLANNED = "planned"
AWAY = "moved_away"  # the day it was planned for: it takes place on another date
HERE = "moved_here"  # the date it was moved to
STRUCK = frozenset({CANCELLED, AWAY})


@dataclass(frozen=True, kw_only=True)
class SessionChanged(DomainEvent):
    """One training of the schedule was changed, its change was edited or withdrawn
    (``withdrawn``: the training is back as planned). Ids and dates only: the rest is in
    the row (``TrainingSessionChange``)."""

    change_id: str
    group_id: str
    slot_id: str
    kind: str  # cancelled | moved | substitute
    held_on: date  # the day by the schedule
    new_date: date | None = None  # of a moved training
    withdrawn: bool = False


@dataclass(frozen=True, kw_only=True)
class SessionNoticeSent(DomainEvent):
    """Somebody confirmed the notice about a change: the athletes of the group and their
    parents are to be told ``TrainingSessionChange.notice_text``. Nothing is ever sent
    about a change without this event."""

    change_id: str
    version: int


@dataclass(frozen=True)
class Occurrence:
    """One training on one day."""

    slot: TrainingSlot
    day: date
    starts_at: str
    ends_at: str
    place: str | None
    state: str = PLANNED
    change: TrainingSessionChange | None = None

    @property
    def key(self) -> str:
        """Names the training in an address."""
        return f"{self.slot.id}:{self.day.isoformat()}"

    @property
    def struck(self) -> bool:
        """It does not take place on this day: shown crossed out, never marked."""
        return self.state in STRUCK

    @property
    def substitute_id(self) -> str | None:
        """Who leads it instead of the coach of the group."""
        if self.change is None or self.struck:
            return None
        return self.change.substitute_user_id


def expand(
    slots: Iterable[TrainingSlot],
    changes: Iterable[TrainingSessionChange],
    first: date,
    last: date,
) -> list[Occurrence]:
    """The trainings from ``first`` to ``last`` in time order. ``slots``: all slots of the
    groups; ``changes``: theirs that touch these days (``changes_of``). A change of a slot
    that was taken off the schedule before the day of the change means nothing."""
    slots = list(slots)
    changes = list(changes)
    by_day = {(c.slot_id, c.held_on): c for c in changes}
    found: list[Occurrence] = []
    for i in range((last - first).days + 1):
        day = first + timedelta(days=i)
        for slot in slots:
            if slot.weekday != day.isoweekday() or not slot.live_on(day):
                continue
            change = by_day.get((slot.id, day))
            plan = (slot, day, slot.starts_at, slot.ends_at, slot.place)
            if change is None:
                found.append(Occurrence(*plan))
            elif change.kind != MOVED:
                found.append(Occurrence(*plan, change.kind, change))
            elif change.new_date == day:
                found.append(_moved(slot, change, MOVED))
            else:
                found.append(Occurrence(*plan, AWAY, change))
    known = {s.id: s for s in slots}
    for change in changes:
        target, origin = change.new_date, known.get(change.slot_id)
        if (
            change.kind == MOVED
            and origin is not None
            and target is not None
            and target != change.held_on
            and first <= target <= last
            and origin.live_on(change.held_on)
        ):
            found.append(_moved(origin, change, HERE))
    return sorted(found, key=lambda o: (o.day, o.starts_at, o.ends_at, o.slot.id))


def _moved(slot: TrainingSlot, change: TrainingSessionChange, state: str) -> Occurrence:
    return Occurrence(
        slot,
        change.new_date or change.held_on,
        change.new_starts_at or slot.starts_at,
        change.new_ends_at or slot.ends_at,
        change.new_place,
        state,
        change,
    )


def changes_of(
    session: Session, club_id: str, group_ids: Sequence[str], first: date, last: date | None
) -> list[TrainingSessionChange]:
    """The changes in force that touch these days: the planned day or the new date is
    among them (``last`` None: no end)."""
    if not group_ids:
        return []
    c = TrainingSessionChange

    def within(column: InstrumentedAttribute[Any]) -> ColumnElement[bool]:
        return and_(column >= first, *([column <= last] if last is not None else []))

    return list(
        session.scalars(
            select(c)
            .where(
                c.club_id == club_id,
                c.group_id.in_(list(group_ids)),
                c.deleted_at.is_(None),
                c.withdrawn_at.is_(None),
                or_(within(c.held_on), within(c.new_date)),
            )
            .order_by(c.held_on, c.id)
        )
    )


def slots_of(session: Session, club_id: str, group_ids: Sequence[str]) -> list[TrainingSlot]:
    if not group_ids:
        return []
    return list(
        session.scalars(
            select(TrainingSlot).where(
                TrainingSlot.club_id == club_id,
                TrainingSlot.group_id.in_(list(group_ids)),
                TrainingSlot.deleted_at.is_(None),
            )
        )
    )


def live_changes_of(
    session: Session, club_id: str, group_id: str, first: date, last: date | None
) -> list[TrainingSessionChange]:
    """The changes of a group without those of a slot taken off the schedule: it has no
    trainings after its last day."""
    ended = {s.id: s.ended_on for s in slots_of(session, club_id, [group_id])}
    return [
        c
        for c in changes_of(session, club_id, [group_id], first, last)
        if (end := ended.get(c.slot_id)) is None or c.held_on <= end
    ]


def trainings_between(
    session: Session, club_id: str, group_ids: Sequence[str], first: date, last: date
) -> list[Occurrence]:
    """``expand`` for these groups, read from the database."""
    return expand(
        slots_of(session, club_id, group_ids),
        changes_of(session, club_id, group_ids, first, last),
        first,
        last,
    )


def closed_by(occurrences: Iterable[Occurrence], day: date, start: str) -> Occurrence | None:
    """Why a training of the group cannot be marked on ``day`` at ``start`` ("HH:MM" or
    empty): the cancelled or moved training that was planned then, as it was planned.
    ``None``: it can be. ``occurrences``: the trainings of that day of one group.

    A start no training has (a sheet opened without the time, an extra training) is
    refused only when everything planned for the day is off: the change of the day would
    otherwise be bypassed by leaving the time out."""
    today = [o for o in occurrences if o.day == day]
    live = {o.starts_at for o in today if not o.struck}
    if start in live:
        return None
    off = {
        o.slot.starts_at: o
        for o in today
        if o.change is not None
        and o.change.held_on == day
        and (o.struck or (o.state == MOVED and o.starts_at != o.slot.starts_at))
    }
    if start in off:
        return off[start]
    return next(iter(off.values()), None) if not live else None


def athletes_of(session: Session, club_id: str, group_id: str, today: date) -> list[str]:
    """Whom a change of the group's training concerns: its athletes of today who train."""
    return list(
        dict.fromkeys(
            session.scalars(
                select(TrainingGroupMember.athlete_id)
                .join(Athlete, Athlete.id == TrainingGroupMember.athlete_id)
                .join(TrainingGroup, TrainingGroup.id == TrainingGroupMember.group_id)
                .where(
                    TrainingGroupMember.club_id == club_id,
                    TrainingGroupMember.group_id == group_id,
                    TrainingGroupMember.deleted_at.is_(None),
                    TrainingGroupMember.joined_on <= today,
                    or_(
                        TrainingGroupMember.left_on.is_(None),
                        TrainingGroupMember.left_on > today,
                    ),
                    Athlete.member_club_id == TrainingGroup.member_club_id,
                    Athlete.deleted_at.is_(None),
                    Athlete.status == AthleteStatus.ACTIVE.value,
                )
                .order_by(Athlete.sort_name)
            )
        )
    )
