"""Who has stopped coming: athletes with a valid membership who missed several trainings in
a row. For «Потребує уваги» (``attention.py``); it only counts and takes no viewer.

What a missed training is:

* the athlete is marked "absent" on a live sheet, or
* the athlete is not marked at all on the sheet of their group, somebody is marked present
  there and nobody absent: the coach marks only those who came. Such a sheet of today says
  nothing yet, people are still coming. A sheet with some marked absent and this one left
  without a mark says nothing about this one.

A training of a group counts from the day the athlete joined it until the day they left.
A cancelled or moved training has no sheet on its old day, and a training written on two
sheets is one training.

The row of misses begins anew after any day on which the athlete came anywhere (another
group, the entrance, a private training) or was excused, and after whatever the other
modules say (``athlete.expected``): the first day of the membership, a freeze, a health
restriction, a word of the family that the athlete will not come."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from datetime import date, time, timedelta
from typing import Any

from sqlalchemy import Select, exists, func, select
from sqlalchemy.orm import Session

from app.core.modules.registry import ModuleAccess, registry
from app.modules.athletes.extensions import TrainingVisit
from app.modules.athletes.models import Athlete
from app.modules.athletes.training import expected_from, training_visits
from app.modules.attendance.extensions import ROSTER_SOURCE, RosterSource, Spell
from app.modules.attendance.models import AttendanceMark, AttendanceSession, MarkStatus
from app.modules.attendance.service import MIN_DAY

LOOK_BACK = timedelta(days=120)  # older trainings are not counted
# Nearly everybody came lately, and the marks of these days show it: only the others are
# looked at closely.
LATELY = timedelta(days=14)
CHUNK = 500

PRESENT, ABSENT, EXCUSED = (s.value for s in MarkStatus)


@dataclass(frozen=True)
class Missing:
    athlete_id: str
    missed: int  # trainings in a row
    first: date  # the day of the first of them
    # The last day before the row: it names the row, and stays while the row grows.
    before: date
    last_mark: date | None  # the last day marked present, ever
    last_private: TrainingVisit | None  # not everybody may be told of it
    sources: tuple[str, ...]  # whose trainings were missed: "group:<id>"


@dataclass(frozen=True)
class _Sheet:
    id: str
    source: str | None
    day: date
    start: time | None

    @property
    def training(self) -> tuple[Any, ...]:
        """Two sheets of one training of a group have the same one."""
        return (self.source, self.day, self.start) if self.source else (self.id,)


def _chunks(ids: Collection[str]) -> Iterator[list[str]]:
    listed = sorted(ids)
    for i in range(0, len(listed), CHUNK):
        yield listed[i : i + CHUNK]


def _sheets(session: Session, club_id: str, first: date, today: date) -> list[_Sheet]:
    s = AttendanceSession
    rows = session.execute(
        select(s.id, s.source, s.held_on, s.start_time)
        .where(s.club_id == club_id, s.deleted_at.is_(None), s.held_on >= first, s.held_on <= today)
        .order_by(s.held_on)
    )
    return [_Sheet(*row) for row in rows]


def _spells(
    session: Session, club_id: str, who: Select[tuple[str]], first: date, today: date
) -> dict[str, list[Spell]]:
    """The groups of each athlete who is in one today, with those left meanwhile."""
    access = ModuleAccess(session, club_id)
    found: dict[str, list[Spell]] = {}
    for module, item in registry.extensions(ROSTER_SOURCE):
        if isinstance(item, RosterSource) and item.spells and access.is_enabled(module):
            for spell in item.spells(session, club_id, who, first, today):
                found.setdefault(spell.athlete_id, []).append(spell)
    return {
        a: spells
        for a, spells in found.items()
        if any(s.left is None or s.left > today for s in spells)
    }


def long_absent(
    session: Session, club_id: str, who: Select[tuple[str]], need: int, today: date
) -> list[Missing]:
    """Those of ``who`` (a statement of ``Athlete.id``) with a valid membership who missed
    their last ``need`` trainings or more. The number of queries does not depend on the
    number of athletes (but for a query more per 500 of those looked at closely)."""
    if need < 1:
        return []
    first = today - LOOK_BACK
    sheets = _sheets(session, club_id, first, today)
    if not sheets:
        return []
    by_source: dict[str, list[_Sheet]] = {}
    for sheet in sheets:
        if sheet.source:
            by_source.setdefault(sheet.source, []).append(sheet)
    days = {source: [s.day for s in found] for source, found in by_source.items()}
    spells = _spells(session, club_id, who, first, today)
    lately = _came_lately(session, club_id, today)
    loose = {}
    if any(s.source is None for s in sheets):
        loose = _marked_absent(session, club_id, first, today)

    def of_groups(athlete_id: str, after: date) -> Iterator[_Sheet]:
        for spell in spells.get(athlete_id, ()):
            held = days.get(spell.source, [])
            begin = max(bisect_left(held, spell.joined), bisect_right(held, after))
            end = len(held) if spell.left is None else bisect_left(held, spell.left)
            yield from by_source.get(spell.source, [])[begin:end]

    def may_reach(athlete_id: str, after: date) -> bool:
        n = loose.get(athlete_id, 0)
        return n >= need or n + sum(1 for _ in of_groups(athlete_id, after)) >= need

    close = {a for a in {*spells, *loose} if may_reach(a, lately.get(a, date.min))}
    close = _among(session, close, who)
    last = _last_days(session, club_id, close, today)
    before = {a: max(last.get(a, {}).values(), default=date.min) for a in close}
    close = {a for a in close if may_reach(a, before[a])}
    if not close:
        return []
    private: dict[str, TrainingVisit] = {}
    for visit in (
        training_visits(session, club_id, sorted(close), MIN_DAY, today, only_private=True) or []
    ):
        private[visit.athlete_id] = visit  # the oldest first: the last one stays
        before[visit.athlete_id] = max(before[visit.athlete_id], visit.on)
    since = expected_from(session, club_id, sorted(close), first, today)
    close = {a for a in close if a in since and since[a] <= today}
    before = {a: max(before[a], since[a] - timedelta(days=1)) for a in close}
    close = {a for a in close if may_reach(a, before[a])}

    # After the day the count starts from, nobody of these is marked present or excused.
    absent = _absent_sheets(session, close)
    unmarked: dict[str, list[_Sheet]] = {}
    row: dict[str, list[_Sheet]] = {}
    for a in close:
        mine = absent.get(a, frozenset())
        for sheet in of_groups(a, before[a]):
            if sheet.id in mine:
                row.setdefault(a, []).append(sheet)
            elif sheet.day < today:
                unmarked.setdefault(a, []).append(sheet)
    only_present = _only_present(session, {s.id for found in unmarked.values() for s in found})
    for a, found in unmarked.items():
        row.setdefault(a, []).extend(s for s in found if s.id in only_present)
    of_nobody = {s.id: s for s in sheets if s.source is None}
    for a in close & loose.keys():
        for sheet_id in absent.get(a, ()):
            other = of_nobody.get(sheet_id)
            if other is not None and other.day > before[a]:
                row.setdefault(a, []).append(other)

    out = []
    for a, missed in row.items():
        n = len({s.training for s in missed})
        if n >= need:
            out.append(
                Missing(
                    athlete_id=a,
                    missed=n,
                    first=min(s.day for s in missed),
                    before=before[a],
                    last_mark=last.get(a, {}).get(PRESENT),
                    last_private=private.get(a),
                    sources=tuple(sorted({s.source for s in missed if s.source})),
                )
            )
    return out


# ---- the marks ----------------------------------------------------------------------------


def _live(club_id: str, first: date, today: date) -> tuple[Any, ...]:
    return (
        AttendanceSession.club_id == club_id,
        AttendanceSession.deleted_at.is_(None),
        AttendanceSession.held_on >= first,
        AttendanceSession.held_on <= today,
    )


def _came_lately(session: Session, club_id: str, today: date) -> dict[str, date]:
    rows = session.execute(
        select(AttendanceMark.athlete_id, func.max(AttendanceSession.held_on))
        .join(AttendanceSession, AttendanceSession.id == AttendanceMark.session_id)
        .where(*_live(club_id, today - LATELY, today), AttendanceMark.status == PRESENT)
        .group_by(AttendanceMark.athlete_id)
    )
    return {athlete_id: day for athlete_id, day in rows}


def _marked_absent(session: Session, club_id: str, first: date, today: date) -> dict[str, int]:
    """How many times each was marked absent on sheets that are of no group."""
    sheets = select(AttendanceSession.id).where(
        *_live(club_id, first, today), AttendanceSession.source.is_(None)
    )
    rows = session.execute(
        select(AttendanceMark.athlete_id, func.count(AttendanceMark.id))
        .where(AttendanceMark.session_id.in_(sheets), AttendanceMark.status == ABSENT)
        .group_by(AttendanceMark.athlete_id)
    )
    return {athlete_id: int(n) for athlete_id, n in rows}


def _among(session: Session, ids: Collection[str], who: Select[tuple[str]]) -> set[str]:
    """Those of ``ids`` that ``who`` names: the sheets know nothing of the viewer."""
    out: set[str] = set()
    for part in _chunks(ids):
        out.update(session.scalars(who.where(Athlete.id.in_(part))))
    return out


# The two below are asked about few athletes: the marks are found by the athlete, and the
# conditions on the sheets do not name what the sheets have an index of. Otherwise SQLite
# reads the sheets of the whole club first.


def _last_days(
    session: Session, club_id: str, ids: Collection[str], today: date
) -> dict[str, dict[str, date]]:
    """The last day each was present and the last day each was excused, however long ago."""
    out: dict[str, dict[str, date]] = {}
    for part in _chunks(ids):
        rows = session.execute(
            select(
                AttendanceMark.athlete_id,
                AttendanceMark.status,
                func.max(AttendanceSession.held_on),
            )
            .join(AttendanceSession, AttendanceSession.id == AttendanceMark.session_id)
            .where(
                AttendanceMark.club_id == club_id,
                AttendanceMark.athlete_id.in_(part),
                AttendanceMark.status.in_((PRESENT, EXCUSED)),
                AttendanceSession.deleted_at.is_(None),
                AttendanceSession.held_on <= today,
            )
            .group_by(AttendanceMark.athlete_id, AttendanceMark.status)
        )
        for athlete_id, status, day in rows:
            out.setdefault(athlete_id, {})[status] = day
    return out


def _absent_sheets(session: Session, ids: Collection[str]) -> dict[str, set[str]]:
    """athlete id -> every sheet that marks the athlete absent: the caller knows which count."""
    out: dict[str, set[str]] = {}
    for part in _chunks(ids):
        rows = session.execute(
            select(AttendanceMark.athlete_id, AttendanceMark.session_id).where(
                AttendanceMark.athlete_id.in_(part), AttendanceMark.status == ABSENT
            )
        )
        for athlete_id, session_id in rows:
            out.setdefault(athlete_id, set()).add(session_id)
    return out


def _only_present(session: Session, ids: Collection[str]) -> set[str]:
    """Those of the sheets on which somebody is present and nobody is marked absent."""

    def somebody(status: str) -> Any:
        return exists().where(
            AttendanceMark.session_id == AttendanceSession.id, AttendanceMark.status == status
        )

    out: set[str] = set()
    for part in _chunks(ids):
        out.update(
            session.scalars(
                select(AttendanceSession.id).where(
                    AttendanceSession.id.in_(part), somebody(PRESENT), ~somebody(ABSENT)
                )
            )
        )
    return out
