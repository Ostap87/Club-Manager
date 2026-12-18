"""Places in a group and its waiting list.

A group may have a limit of places (``TrainingGroup.capacity``; None: no limit). Whoever
does not fit waits in the queue of the group and moves in by himself when a place frees
up: the first of the queue becomes a member the same day, in the transaction of the
change that freed the place.

Who holds a place: a current member whose athlete is in the database, in the member club
of the group and has not left the club for good (somebody on a pause keeps the place).
The same people may wait in a queue; an athlete who left the club, was deleted or moved
to another member club drops out of every queue, and gives up the place in every group
with a limit: the membership ends that day (``release_gone``), so coming back never
takes a group over its limit. The athlete is added again, or waits in the queue.

A group with a limit never goes over it when somebody comes back (restored from the
deleted, back from «Вибув», back in the member club): a membership that was not ended
when the athlete left (the reaction failed, or the athlete's row was changed straight
in the database) and would take the group over its limit now ends, and the athlete
waits at the end of the queue (``return_over_limit``). A pause or its end is no return:
a member of a group over its limit by the administrator's will keeps the place.
Only an administrator puts somebody over the limit, by hand and with an entry in the
audit log.

This file knows nothing about permissions: ``GroupService`` checks them and calls it. It
needs only a session and the club, so the subscriber of the athletes' events (an athlete
left or was deleted) uses it too.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import ColumnElement, and_, event, func, inspect, or_, select
from sqlalchemy.orm import Session, object_session

from app.core.audit.service import actor_for, record
from app.core.clock import club_today
from app.core.db import get_db
from app.core.events.bus import DomainEvent, bus
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.service import AthleteDeleted, AthleteRestored, AthleteUpdated
from app.modules.groups.models import TrainingGroup, TrainingGroupMember, WaitlistEntry

CAPACITY_MAX = 1000
NOTE_MAX = 500
PROMOTED, JOINED, REMOVED, DROPPED = "promoted", "joined", "removed", "dropped"
# Audit actions (``audit.action.<name>`` in the locale).
AUDIT_PROMOTED = "waitlist_promoted"
AUDIT_OVER_LIMIT = "group_over_limit"
AUDIT_RETURN_QUEUED = "waitlist_return_queued"
# Fields of an athlete that decide whether the athlete holds a place or may wait.
ATHLETE_FIELDS = frozenset({"status", "member_club"})


@dataclass(frozen=True, kw_only=True)
class GroupPlaceFreed(DomainEvent):
    """A group with a limit has free places. ``free``: how many at that moment, before
    anybody moved in from the queue (None: the limit was taken off)."""

    group_id: str
    free: int | None


@dataclass(frozen=True, kw_only=True)
class WaitlistPromoted(DomainEvent):
    """The athlete moved from the queue into the group by himself."""

    group_id: str
    athlete_id: str


@dataclass(frozen=True, kw_only=True)
class ReturnQueued(DomainEvent):
    """The athlete came back to a full group: not over the limit, at the end of its
    queue (``position``) instead."""

    group_id: str
    athlete_id: str
    position: int


@dataclass(frozen=True, kw_only=True)
class AthleteCameBack(DomainEvent):
    """The athlete is back in the club of some groups: «Вибув» changed to another
    status, or the athlete moved to another member club. Published by this module
    itself (``_came_back``) while the change is made, because ``AthleteUpdated`` does
    not tell what the status was before: a pause or the end of a pause is no return."""

    athlete_id: str


@dataclass(frozen=True)
class Places:
    """The places of one group: the limit, how many are taken, how many people wait."""

    capacity: int | None = None
    taken: int = 0
    waiting: int = 0

    @property
    def free(self) -> int | None:
        """Free places; None when the group has no limit."""
        return None if self.capacity is None else max(self.capacity - self.taken, 0)

    @property
    def full(self) -> bool:
        return self.capacity is not None and self.taken >= self.capacity


def _in_club() -> ColumnElement[bool]:
    """The athlete (joined with the group) may hold a place or wait for one."""
    return and_(
        Athlete.deleted_at.is_(None),
        Athlete.member_club_id == TrainingGroup.member_club_id,
        Athlete.status != AthleteStatus.LEFT.value,
    )


def _gone() -> ColumnElement[bool]:
    """The opposite of ``_in_club``, written out: a missing member club is "gone" too."""
    return or_(
        Athlete.deleted_at.is_not(None),
        Athlete.status == AthleteStatus.LEFT.value,
        Athlete.member_club_id.is_(None),
        Athlete.member_club_id != TrainingGroup.member_club_id,
    )


def taken(session: Session, club_id: str, group_ids: Sequence[str]) -> dict[str, int]:
    """How many places are taken in each group."""
    if not group_ids:
        return {}
    stmt = (
        select(TrainingGroupMember.group_id, func.count(TrainingGroupMember.id))
        .join(Athlete, Athlete.id == TrainingGroupMember.athlete_id)
        .join(TrainingGroup, TrainingGroup.id == TrainingGroupMember.group_id)
        .where(
            TrainingGroupMember.club_id == club_id,
            TrainingGroupMember.group_id.in_(list(group_ids)),
            TrainingGroupMember.deleted_at.is_(None),
            TrainingGroupMember.left_on.is_(None),
            _in_club(),
        )
        .group_by(TrainingGroupMember.group_id)
    )
    return {gid: int(n) for gid, n in session.execute(stmt)}


def _entries(session: Session, club_id: str, *where: Any) -> Any:
    """Entries that have not ended, with their athlete and group, in queue order."""
    return (
        select(WaitlistEntry, Athlete)
        .join(Athlete, Athlete.id == WaitlistEntry.athlete_id)
        .join(TrainingGroup, TrainingGroup.id == WaitlistEntry.group_id)
        .where(
            WaitlistEntry.club_id == club_id,
            WaitlistEntry.deleted_at.is_(None),
            WaitlistEntry.ended_on.is_(None),
            TrainingGroup.deleted_at.is_(None),
            *where,
        )
        .order_by(WaitlistEntry.position, WaitlistEntry.created_at, WaitlistEntry.id)
    )


def queue(session: Session, club_id: str, group_id: str) -> list[tuple[WaitlistEntry, Athlete]]:
    """The queue of a group, the first to move in first. The place of an entry in this
    list plus one is its position."""
    stmt = _entries(session, club_id, WaitlistEntry.group_id == group_id, _in_club())
    return [(e, a) for e, a in session.execute(stmt)]


def waiting(session: Session, club_id: str, group_ids: Sequence[str]) -> dict[str, int]:
    """How many people wait for a place in each group."""
    if not group_ids:
        return {}
    stmt = (
        select(WaitlistEntry.group_id, func.count(WaitlistEntry.id))
        .join(Athlete, Athlete.id == WaitlistEntry.athlete_id)
        .join(TrainingGroup, TrainingGroup.id == WaitlistEntry.group_id)
        .where(
            WaitlistEntry.club_id == club_id,
            WaitlistEntry.group_id.in_(list(group_ids)),
            WaitlistEntry.deleted_at.is_(None),
            WaitlistEntry.ended_on.is_(None),
            _in_club(),
        )
        .group_by(WaitlistEntry.group_id)
    )
    return {gid: int(n) for gid, n in session.execute(stmt)}


def places(session: Session, club_id: str, groups: Sequence[TrainingGroup]) -> dict[str, Places]:
    ids = [g.id for g in groups]
    held, wait = taken(session, club_id, ids), waiting(session, club_id, ids)
    return {g.id: Places(g.capacity, held.get(g.id, 0), wait.get(g.id, 0)) for g in groups}


def position_of(session: Session, club_id: str, group_id: str, athlete_id: str) -> int | None:
    """The athlete's position in the queue of the group; None: not in it."""
    for index, (_entry, athlete) in enumerate(queue(session, club_id, group_id), start=1):
        if athlete.id == athlete_id:
            return index
    return None


def renumber(session: Session, club_id: str, group_id: str) -> None:
    """Positions 1, 2, 3... in the order the queue has now."""
    stmt = _entries(session, club_id, WaitlistEntry.group_id == group_id)
    for index, (entry, _athlete) in enumerate(session.execute(stmt), start=1):
        if entry.position != index:
            entry.position = index


def end(entry: WaitlistEntry, today: date, outcome: str) -> None:
    entry.ended_on = today
    entry.outcome = outcome


def drop_gone(
    session: Session,
    club_id: str,
    today: date,
    *,
    group_id: str | None = None,
    athlete_id: str | None = None,
) -> None:
    """Take out of the queues (of one group, of one athlete, or all) whoever may not wait
    any more: left the club for good, is deleted, or is in another member club now."""
    where = [_gone()]
    if group_id is not None:
        where.append(WaitlistEntry.group_id == group_id)
    if athlete_id is not None:
        where.append(WaitlistEntry.athlete_id == athlete_id)
    touched = set()
    for entry, _athlete in session.execute(_entries(session, club_id, *where)).all():
        end(entry, today, DROPPED)
        touched.add(entry.group_id)
    if touched:
        session.flush()
        for gid in touched:
            renumber(session, club_id, gid)
        session.flush()


def release_gone(
    session: Session,
    club_id: str,
    today: date,
    *,
    group_id: str | None = None,
    athlete_id: str | None = None,
) -> list[TrainingGroup]:
    """End the membership, in groups with a limit (of one group, of one athlete, or
    all), of whoever holds a place no longer: left the club for good, is deleted, or is
    in another member club now. Otherwise the athlete would take the place back by
    coming back, over the limit and past the queue. Answers with the groups touched."""
    where = [
        TrainingGroupMember.club_id == club_id,
        TrainingGroupMember.deleted_at.is_(None),
        TrainingGroupMember.left_on.is_(None),
        TrainingGroup.deleted_at.is_(None),
        TrainingGroup.capacity.is_not(None),
        _gone(),
    ]
    if group_id is not None:
        where.append(TrainingGroupMember.group_id == group_id)
    if athlete_id is not None:
        where.append(TrainingGroupMember.athlete_id == athlete_id)
    rows = session.execute(
        select(TrainingGroupMember, TrainingGroup)
        .join(Athlete, Athlete.id == TrainingGroupMember.athlete_id)
        .join(TrainingGroup, TrainingGroup.id == TrainingGroupMember.group_id)
        .where(*where)
        .order_by(TrainingGroup.id)
    ).all()
    groups: dict[str, TrainingGroup] = {}
    for member, group in rows:
        member.left_on = today
        groups[group.id] = group
    if rows:
        session.flush()
    return list(groups.values())


def return_over_limit(
    session: Session, club_id: str, today: date, athlete_id: str
) -> list[TrainingGroup]:
    """The athlete is back (restored, back from «Вибув», in the member club of the group
    again: never a pause or its end) and still has a membership in a group with a limit
    that the athlete would now take over it: that membership ends today and the athlete
    waits at the end of the queue of the group. Written to the audit log as automatic
    and told to the subscribers of ``ReturnQueued`` after the commit. Answers with
    the groups touched."""
    session.flush()
    rows = session.execute(
        select(TrainingGroupMember, TrainingGroup, Athlete)
        .join(Athlete, Athlete.id == TrainingGroupMember.athlete_id)
        .join(TrainingGroup, TrainingGroup.id == TrainingGroupMember.group_id)
        .where(
            TrainingGroupMember.club_id == club_id,
            TrainingGroupMember.athlete_id == athlete_id,
            TrainingGroupMember.deleted_at.is_(None),
            TrainingGroupMember.left_on.is_(None),
            TrainingGroup.deleted_at.is_(None),
            TrainingGroup.capacity.is_not(None),
            _in_club(),
        )
        .order_by(TrainingGroup.id)
    ).all()
    touched: list[TrainingGroup] = []
    for member, group, athlete in rows:
        assert group.capacity is not None
        held = taken(session, club_id, [group.id]).get(group.id, 0)
        if held <= group.capacity:
            continue
        member.left_on = today
        waits = session.execute(
            _entries(session, club_id, WaitlistEntry.group_id == group.id)
        ).all()
        if not any(entry.athlete_id == athlete_id for entry, _a in waits):
            session.add(
                WaitlistEntry(
                    club_id=club_id,
                    group_id=group.id,
                    athlete_id=athlete_id,
                    position=len(waits) + 1,
                    added_on=today,
                )
            )
        session.flush()
        renumber(session, club_id, group.id)
        session.flush()
        position = position_of(session, club_id, group.id, athlete_id) or len(waits) + 1
        record(
            session,
            AUDIT_RETURN_QUEUED,
            "training_group_member",
            member.id,
            summary="automatic: came back to a full group, waits at the end of the queue",
            # Field names with a label of their own (``groups.field.<name>``), and
            # names next to the ids: the journal is read by people.
            changes={
                "automatic": [None, True],
                "promoted_group": [None, group.name],
                "promoted_athlete": [None, athlete.full_name],
                "promoted_group_id": [None, group.id],
                "promoted_athlete_id": [None, athlete.id],
                "left_on": [None, today.isoformat()],
                "places_taken": [held, held - 1],
                "queue_position": [None, position],
            },
            club_id=club_id,
        )
        bus.publish(
            session,
            ReturnQueued(
                club_id=club_id,
                actor_id=actor_for(session).user_id,
                group_id=group.id,
                athlete_id=athlete_id,
                position=position,
            ),
        )
        touched.append(group)
    return touched


def leave_queue(
    session: Session, club_id: str, group_id: str, athlete_ids: Sequence[str], today: date
) -> None:
    """The athletes were added to the group by hand: they wait for it no longer."""
    if not athlete_ids:
        return
    stmt = _entries(
        session,
        club_id,
        WaitlistEntry.group_id == group_id,
        WaitlistEntry.athlete_id.in_(list(athlete_ids)),
    )
    rows = session.execute(stmt).all()
    for entry, _athlete in rows:
        end(entry, today, JOINED)
    if rows:
        session.flush()
        renumber(session, club_id, group_id)
        session.flush()


def fill(session: Session, club_id: str, group: TrainingGroup, today: date) -> list[str]:
    """Move athletes from the queue into the free places of the group, the first of the
    queue first: each becomes a member with ``joined_on`` = ``today``. Answers with the
    athletes who moved in. Part of the caller's transaction; every move is written to
    the audit log as automatic and told to the subscribers of ``WaitlistPromoted`` after
    the commit."""
    session.flush()
    drop_gone(session, club_id, today, group_id=group.id)
    rows = queue(session, club_id, group.id)
    if not rows:
        return []
    if group.capacity is not None:
        free = group.capacity - taken(session, club_id, [group.id]).get(group.id, 0)
        rows = rows[: max(free, 0)]
    actor_id = actor_for(session).user_id
    moved: list[str] = []
    for entry, athlete in rows:
        member = session.scalar(
            select(TrainingGroupMember).where(
                TrainingGroupMember.club_id == club_id,
                TrainingGroupMember.group_id == group.id,
                TrainingGroupMember.athlete_id == athlete.id,
                TrainingGroupMember.deleted_at.is_(None),
                TrainingGroupMember.left_on.is_(None),
            )
        )
        end(entry, today, PROMOTED)
        if member is not None:  # never by the rules of the queue; the place is taken
            continue
        member = TrainingGroupMember(
            club_id=club_id, group_id=group.id, athlete_id=athlete.id, joined_on=today
        )
        session.add(member)
        session.flush()
        record(
            session,
            AUDIT_PROMOTED,
            "training_group_member",
            member.id,
            summary="automatic: a place freed up, the first of the waiting list moved in",
            # Field names with a label of their own (``groups.field.<name>``), and
            # names next to the ids: the journal is read by people.
            changes={
                "automatic": [None, True],
                "promoted_group": [None, group.name],
                "promoted_athlete": [None, athlete.full_name],
                "promoted_group_id": [None, group.id],
                "promoted_athlete_id": [None, athlete.id],
                "joined_on": [None, today.isoformat()],
            },
            club_id=club_id,
        )
        bus.publish(
            session,
            WaitlistPromoted(
                club_id=club_id, actor_id=actor_id, group_id=group.id, athlete_id=athlete.id
            ),
        )
        moved.append(athlete.id)
    session.flush()
    renumber(session, club_id, group.id)
    session.flush()
    return moved


def place_freed(session: Session, club_id: str, group: TrainingGroup, today: date) -> list[str]:
    """Call after a change that may have freed a place (a member left, the limit was
    raised or taken off, an athlete left the club): tells the subscribers of
    ``GroupPlaceFreed`` and lets the queue move in. Does nothing while the group is
    still full, and while the group does not train («Група тренується» is off): its
    queue waits until the group trains again."""
    session.flush()
    if not group.is_active:
        return []
    free: int | None = None
    if group.capacity is not None:
        # Whoever left the club and still has a row here (an earlier reaction to the
        # athlete's change failed) gives the place up now.
        release_gone(session, club_id, today, group_id=group.id)
        free = group.capacity - taken(session, club_id, [group.id]).get(group.id, 0)
        if free <= 0:
            return []
    elif not waiting(session, club_id, [group.id]):
        return []  # no limit and nobody waits: nothing was freed for anybody
    bus.publish(
        session,
        GroupPlaceFreed(
            club_id=club_id, actor_id=actor_for(session).user_id, group_id=group.id, free=free
        ),
    )
    return fill(session, club_id, group, today)


# ---- athletes who leave the club ------------------------------------------------------


def athlete_changed(session: Session, club_id: str, athlete_id: str, today: date) -> None:
    """The athlete left the club, was deleted or moved to another member club: out of
    the queues and out of the groups with a limit, and the places the athlete held go
    to those who wait. Does nothing for an athlete who holds no such place (any more),
    so saving the card again tells nobody that a place was freed. The return of the
    athlete is ``return_over_limit``, on ``AthleteRestored`` and ``AthleteCameBack``
    only: a member of a group that is over its limit by the administrator's will (the
    limit lowered below the members, added over the limit by hand) keeps the place when
    the status changes between active and paused."""
    athlete = session.get(Athlete, athlete_id)
    if athlete is None or athlete.club_id != club_id:
        return
    drop_gone(session, club_id, today, athlete_id=athlete_id)
    for group in release_gone(session, club_id, today, athlete_id=athlete_id):
        place_freed(session, club_id, group, today)


def athlete_returned(session: Session, club_id: str, athlete_id: str, today: date) -> None:
    """The athlete is back: a membership left over from before does not take a group
    over its limit (``return_over_limit``)."""
    athlete = session.get(Athlete, athlete_id)
    if athlete is None or athlete.club_id != club_id:
        return
    return_over_limit(session, club_id, today, athlete_id)


def _came_back(target: Athlete, value: object, oldvalue: object, initiator: Any) -> None:
    """A change of the status or of the member club of a stored athlete that brings the
    athlete back into the groups of a club: tell ``AthleteCameBack`` after the commit."""
    session = object_session(target)
    if session is None or not inspect(target).persistent or value == oldvalue:
        return
    if initiator.key == "status":
        back = oldvalue == AthleteStatus.LEFT.value and value != AthleteStatus.LEFT.value
    else:  # member_club_id
        back = value is not None
    if back:
        bus.publish(
            session,
            AthleteCameBack(
                club_id=target.club_id,
                actor_id=actor_for(session).user_id,
                athlete_id=target.id,
            ),
        )


for _attr in (Athlete.status, Athlete.member_club_id):
    if not event.contains(_attr, "set", _came_back):
        event.listen(_attr, "set", _came_back, active_history=True)


def _on_athlete(evt: AthleteDeleted | AthleteUpdated | AthleteRestored) -> None:
    if isinstance(evt, AthleteUpdated) and not ATHLETE_FIELDS.intersection(evt.fields):
        return
    with get_db().session() as session:
        today = club_today(session, evt.club_id)
        athlete_changed(session, evt.club_id, evt.athlete_id, today)
        if isinstance(evt, AthleteRestored):
            athlete_returned(session, evt.club_id, evt.athlete_id, today)
        session.commit()


def _on_came_back(evt: AthleteCameBack) -> None:
    with get_db().session() as session:
        athlete_returned(session, evt.club_id, evt.athlete_id, club_today(session, evt.club_id))
        session.commit()


def on_startup() -> None:
    bus.subscribe(AthleteDeleted, _on_athlete)
    bus.subscribe(AthleteUpdated, _on_athlete)
    bus.subscribe(AthleteRestored, _on_athlete)
    bus.subscribe(AthleteCameBack, _on_came_back)
