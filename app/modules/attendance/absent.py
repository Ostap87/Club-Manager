"""Who has stopped coming: athletes with a valid membership who missed several trainings in
a row. For «Потребує уваги» (``attention.py``); it only counts, the same for every viewer.

What a missed training is:

* the athlete is marked "absent" on a live sheet, or
* the athlete is not marked at all on the sheet of their group, and the sheet looks finished
  by a coach who marks only those who came (``_finished``): nobody is marked absent, two or
  more are present and they are a third of the list or more. A sheet begun and left, or one
  with the few who scanned a code at the entrance, says nothing about the others. Nor does
  a sheet of today: people are still coming. Such misses are counted apart (``silent``).

A training of a group counts from the day the athlete joined it until the day they left.
A cancelled or moved training has no sheet on its old day, and a training written on two
sheets is one training. A training with an excused mark, or one the family said beforehand
the athlete would not come to (``athletes.training.told_away``), is passed over: it is no
miss and ends nothing. While such a word is about today, the row is counted but not shown
(``told``): the family has just written to the club.

The row of misses begins anew after any day on which the athlete came anywhere (another
group, the entrance, a private training) and after whatever the other modules say
(``athlete.expected``): the first day of the membership, a freeze, a restriction that
forbids training."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass
from datetime import date, time, timedelta
from typing import Any, NamedTuple

from sqlalchemy import ColumnElement, Select, and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.core.modules.registry import ModuleAccess, registry
from app.modules.athletes.extensions import TrainingVisit, Viewer
from app.modules.athletes.models import Athlete
from app.modules.athletes.training import expected_from, told_away, training_visits
from app.modules.attendance.extensions import ROSTER_SOURCE, RosterSource, Spell
from app.modules.attendance.models import AttendanceMark, AttendanceSession, MarkStatus
from app.modules.attendance.service import MIN_DAY

LOOK_BACK = timedelta(days=120)  # older trainings are not counted
# These days are read for everybody, the older ones only for those whose row of misses began
# before them. Whoever had no training at all in these days is not shown.
NEAR = timedelta(days=45)
# What a sheet without absent marks must have to say who did not come.
PRESENT_AT_LEAST, PRESENT_SHARE = 2, 3  # two people, one of three
CHUNK = 500

PRESENT, ABSENT, EXCUSED = (s.value for s in MarkStatus)


@dataclass(frozen=True)
class Missing:
    athlete_id: str
    missed: int  # trainings in a row
    silent: int  # of them, those without a mark: the sheet only does not name the athlete
    first: date  # the day of the first of them
    # The last day before the row: it names the row, and stays while the row grows. It may
    # be a day not everybody may know of (a freeze, a private training).
    before: date
    last_mark: date | None  # the last day marked present, ever
    last_private: TrainingVisit | None  # not everybody may be told of it
    groups: tuple[tuple[str, str], ...]  # whose trainings were missed: "group:<id>", name
    told: bool = False  # the family has said the athlete is not coming today


class _Sheet(NamedTuple):
    id: str
    source: str | None
    day: date
    start: time | None

    @property
    def training(self) -> tuple[Any, ...]:
        """Two sheets of one training of a group have the same one."""
        return (self.source, self.day, self.start) if self.source else (self.id,)


class _Held:
    """The sheets, the oldest first, by the group they are of."""

    def __init__(self, sheets: Iterable[_Sheet], spells: dict[str, list[Spell]]) -> None:
        self.spells = spells
        self.of: dict[str, list[_Sheet]] = {}
        self.of_nobody: dict[str, _Sheet] = {}
        for sheet in sheets:
            if sheet.source:
                self.of.setdefault(sheet.source, []).append(sheet)
            else:
                self.of_nobody[sheet.id] = sheet
        self.days = {source: [s.day for s in found] for source, found in self.of.items()}

    def _part(self, spell: Spell, after: date) -> slice:
        days = self.days.get(spell.source, [])
        begin = max(bisect_left(days, spell.joined), bisect_right(days, after))
        end = len(days) if spell.left is None else bisect_left(days, spell.left)
        return slice(begin, max(begin, end))

    def count(self, athlete_id: str, after: date) -> int:
        parts = (self._part(s, after) for s in self.spells.get(athlete_id, ()))
        return sum(p.stop - p.start for p in parts)

    def of_groups(self, athlete_id: str, after: date) -> Iterator[_Sheet]:
        for spell in self.spells.get(athlete_id, ()):
            yield from self.of.get(spell.source, [])[self._part(spell, after)]


def _chunks(ids: Collection[str]) -> Iterator[list[str]]:
    listed = sorted(ids)
    for i in range(0, len(listed), CHUNK):
        yield listed[i : i + CHUNK]


def _rosters(session: Session, club_id: str) -> list[RosterSource]:
    access = ModuleAccess(session, club_id)
    return [
        item
        for module, item in registry.extensions(ROSTER_SOURCE)
        if isinstance(item, RosterSource) and access.is_enabled(module)
    ]


def _spells(
    session: Session,
    club_id: str,
    who: Select[tuple[str]],
    first: date,
    today: date,
    sources: Collection[str] | None = None,
) -> dict[str, list[Spell]]:
    found: dict[str, list[Spell]] = {}
    for item in _rosters(session, club_id):
        if item.spells is not None:
            for spell in item.spells(session, club_id, who, first, today, sources):
                found.setdefault(spell.athlete_id, []).append(spell)
    return found


def _sizes(
    session: Session, club_id: str, who: Select[tuple[str]], first: date, today: date
) -> tuple[dict[str, int], int]:
    """How many were on each list on some day, and the most lists one athlete was on."""
    sizes: dict[str, int] = {}
    most = 0
    for item in _rosters(session, club_id):
        if item.sizes is not None:
            found, lists = item.sizes(session, club_id, who, first, today)
            sizes |= found
            most += lists
    return sizes, most


def long_absent(
    session: Session,
    club_id: str,
    who: Select[tuple[str]],
    need: int,
    today: date,
    viewer: Viewer | None = None,
) -> list[Missing]:
    """Those of ``who`` (a statement of ``Athlete.id``) with a valid membership who missed
    their last ``need`` trainings or more. The number of queries does not depend on the
    number of athletes (but for a query more per 500 of those looked at closely)."""
    if need < 1:
        return []
    first, near = today - LOOK_BACK, today - NEAR
    # Whoever has left the club since was on the lists of the days before that.
    everybody = select(Athlete.id).where(Athlete.club_id == club_id)
    sheets = _sheets(session, club_id, near, today)
    if not sheets:
        return []
    of_nobody = any(s.source is None for s in sheets)
    loose = _marked_absent(session, club_id, near, today) if of_nobody else {}
    sizes, lists = _sizes(session, club_id, everybody, first, today)
    who = who.where(_long_away(club_id, sheets, need, lists, bool(loose), today))
    trained = {s.source for s in sheets}
    spells = {
        a: found
        for a, found in _spells(session, club_id, who, first, today).items()
        # In a group today; the groups they left meanwhile count as well.
        if any(s.left is None or s.left > today for s in found)
        and any(s.source in trained for s in found)
    }
    close = {*spells, *_among(session, loose.keys() - spells.keys(), who)}
    if not close:
        return []
    held = _Held(sheets, spells)
    came = _last_present(session, close, today)
    before = {a: came.get(a, date.min) for a in close}

    def may_reach(a: str) -> bool:
        """Of whom the older sheets are not read yet, nothing is known."""
        return before[a] < near or loose.get(a, 0) + held.count(a, before[a]) >= need

    close = {a for a in close if may_reach(a)}
    since = expected_from(session, club_id, sorted(close), first, today, viewer)
    close = {a for a in close if a in since and since[a] <= today}
    before |= {a: max(before[a], since[a] - timedelta(days=1)) for a in close}
    close = {a for a in close if may_reach(a)}
    private: dict[str, TrainingVisit] = {}
    for visit in (
        training_visits(session, club_id, sorted(close), MIN_DAY, today, only_private=True) or []
    ):
        private[visit.athlete_id] = visit  # the oldest first: the last one stays
        before[visit.athlete_id] = max(before[visit.athlete_id], visit.on)

    close = {a for a in close if may_reach(a)}
    longer = {s.source for a in close if before[a] < near for s in held.spells.get(a, ())}
    if any(before[a] < near for a in close):
        held = _Held(
            [*_sheets(session, club_id, first, near - timedelta(days=1), longer), *sheets],
            held.spells,
        )

    def on_lists(sources: set[str]) -> dict[str, list[Spell]]:
        return _spells(session, club_id, everybody, first, today, sources)

    absent, excused = _marks(session, close)
    row: dict[str, list[_Sheet]] = {}
    unmarked: dict[str, list[_Sheet]] = {}
    for a in close:
        for sheet in held.of_groups(a, before[a]):
            if sheet.id in absent.get(a, ()):
                row.setdefault(a, []).append(sheet)
            elif sheet.id not in excused.get(a, ()) and sheet.day < today:
                unmarked.setdefault(a, []).append(sheet)
        for sheet_id in absent.get(a, ()):
            other = held.of_nobody.get(sheet_id)
            if other is not None and other.day > before[a]:
                row.setdefault(a, []).append(other)
    finished = _finished(session, {s.id: s for u in unmarked.values() for s in u}, sizes, on_lists)
    silent = {a: [s for s in found if s.id in finished] for a, found in unmarked.items()}
    close = {a for a in close if len(row.get(a, ())) + len(silent.get(a, ())) >= need}
    away = told_away(session, club_id, sorted(close), first, today)

    out = []
    for a in close:
        # One of two sheets of a training may excuse the athlete the other one misses.
        passed = {s.training for s in held.of_groups(a, before[a]) if s.id in excused.get(a, ())}
        marked, missed = row.get(a, []), []
        for sheet in [*marked, *silent.get(a, [])]:
            told = any(x.covers(sheet.source, sheet.day, sheet.start) for x in away.get(a, ()))
            if not told and sheet.training not in passed:
                missed.append(sheet)
        n = len({s.training for s in missed})
        if n >= need:
            sure = {s.training for s in missed if s in marked}
            of = {s.source for s in missed}
            out.append(
                Missing(
                    athlete_id=a,
                    missed=n,
                    silent=n - len(sure),
                    first=min(s.day for s in missed),
                    before=before[a],
                    last_mark=came.get(a),
                    last_private=private.get(a),
                    groups=tuple(
                        sorted({(s.source, s.name) for s in spells.get(a, ()) if s.source in of})
                    ),
                    told=any(x.now(today) for x in away.get(a, ())),
                )
            )
    return out


# ---- the marks ----------------------------------------------------------------------------


def _live(club_id: str, first: date, last: date) -> tuple[ColumnElement[bool], ...]:
    return (
        AttendanceSession.club_id == club_id,
        AttendanceSession.deleted_at.is_(None),
        AttendanceSession.held_on >= first,
        AttendanceSession.held_on <= last,
    )


def _sheets(
    session: Session, club_id: str, first: date, last: date, sources: Collection[str] | None = None
) -> list[_Sheet]:
    """``sources``: only the sheets of these groups, and those of no group."""
    s = AttendanceSession
    stmt = select(s.id, s.source, s.held_on, s.start_time).where(*_live(club_id, first, last))
    if sources is not None:
        stmt = stmt.where(or_(s.source.is_(None), s.source.in_(sorted(sources))))
    return [_Sheet._make(row) for row in session.execute(stmt.order_by(s.held_on))]


def _long_away(
    club_id: str, sheets: list[_Sheet], need: int, lists: int, loose: bool, today: date
) -> ColumnElement[bool]:
    """The condition that leaves out nearly everybody: whoever cannot have missed ``need``
    trainings since they came. Of so many misses over ``lists`` groups at least a share is
    of one group, and whoever came on the day of its last training but so many, or later,
    has not missed them."""
    near = today - NEAR
    days: dict[str | None, list[date]] = {}
    for sheet in sheets:
        days.setdefault(sheet.source, []).append(sheet.day)

    def not_since(share: int, sources: Iterable[str | None]) -> ColumnElement[bool]:
        last = (days[s][-share] for s in sources if len(days[s]) >= share)
        return Athlete.id.not_in(_came_since(club_id, max(last, default=near), today))

    away = not_since(-(-need // max(1, lists)), (s for s in days if s))
    if not loose:
        return away
    # The sheets of no group are one list more, for those marked absent on them.
    on_them = Athlete.id.in_(_absent_marks(club_id, near, today))
    return or_(away, and_(on_them, not_since(-(-need // (lists + 1)), days)))


def _came_since(club_id: str, first: date, today: date) -> Select[tuple[str]]:
    return (
        select(AttendanceMark.athlete_id)
        .join(AttendanceSession, AttendanceSession.id == AttendanceMark.session_id)
        .where(*_live(club_id, first, today), AttendanceMark.status == PRESENT)
    )


def _absent_marks(club_id: str, first: date, today: date) -> Select[tuple[str]]:
    """Whom the sheets that are of no group mark absent, once for each mark."""
    sheets = select(AttendanceSession.id).where(
        *_live(club_id, first, today), AttendanceSession.source.is_(None)
    )
    return select(AttendanceMark.athlete_id).where(
        AttendanceMark.session_id.in_(sheets), AttendanceMark.status == ABSENT
    )


def _marked_absent(session: Session, club_id: str, first: date, today: date) -> dict[str, int]:
    marks = _absent_marks(club_id, first, today)
    rows = session.execute(
        marks.add_columns(func.count(AttendanceMark.id)).group_by(AttendanceMark.athlete_id)
    )
    return {athlete_id: int(n) for athlete_id, n in rows}


def _among(session: Session, ids: Collection[str], who: Select[tuple[str]]) -> set[str]:
    """Those of ``ids`` that ``who`` names: the sheets know nothing of the viewer."""
    out: set[str] = set()
    for part in _chunks(ids):
        out.update(session.scalars(who.where(Athlete.id.in_(part))))
    return out


# The two below are asked about few athletes: the marks are found by the athlete, and the
# conditions do not name the club, which both tables have an index of. Otherwise SQLite
# reads the marks or the sheets of the whole club first.


def _last_present(session: Session, ids: Collection[str], today: date) -> dict[str, date]:
    """The last day each was present, however long ago."""
    out: dict[str, date] = {}
    for part in _chunks(ids):
        rows = session.execute(
            select(AttendanceMark.athlete_id, func.max(AttendanceSession.held_on))
            .join(AttendanceSession, AttendanceSession.id == AttendanceMark.session_id)
            .where(
                AttendanceMark.athlete_id.in_(part),
                AttendanceMark.status == PRESENT,
                AttendanceSession.deleted_at.is_(None),
                AttendanceSession.held_on <= today,
            )
            .group_by(AttendanceMark.athlete_id)
        )
        out.update({athlete_id: day for athlete_id, day in rows})
    return out


def _marks(
    session: Session, ids: Collection[str]
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """athlete id -> every sheet that marks the athlete absent, and every one that excuses:
    the caller knows which count."""
    absent: dict[str, set[str]] = {}
    excused: dict[str, set[str]] = {}
    for part in _chunks(ids):
        rows = session.execute(
            select(
                AttendanceMark.athlete_id, AttendanceMark.session_id, AttendanceMark.status
            ).where(
                AttendanceMark.athlete_id.in_(part), AttendanceMark.status.in_((ABSENT, EXCUSED))
            )
        )
        for athlete_id, session_id, status in rows:
            to = absent if status == ABSENT else excused
            to.setdefault(athlete_id, set()).add(session_id)
    return absent, excused


def _finished(
    session: Session,
    sheets: dict[str, _Sheet],
    sizes: dict[str, int],
    on_lists: Callable[[set[str]], dict[str, list[Spell]]],
) -> set[str]:
    """Those of the sheets that say who did not come by not marking them, by the
    list of that day: with those who have left the club since."""

    def marked(status: str) -> Any:
        return func.sum(case((AttendanceMark.status == status, 1), else_=0))

    present: dict[str, int] = {}
    for part in _chunks(sheets):
        rows = session.execute(
            select(AttendanceMark.session_id, marked(PRESENT))
            .where(AttendanceMark.session_id.in_(part))
            .group_by(AttendanceMark.session_id)
            .having(marked(ABSENT) == 0, marked(PRESENT) >= PRESENT_AT_LEAST)
        )
        present.update({session_id: int(n) for session_id, n in rows})

    def third(sheet_id: str, listed: int) -> bool:
        return present[sheet_id] * PRESENT_SHARE >= listed

    # A third of everybody who was on the list on some day is one of that day's too; the
    # people of the day are counted only where it is not.
    sure = {i for i in present if third(i, sizes.get(sheets[i].source or "", 0))}
    doubtful = present.keys() - sure
    if not doubtful:
        return sure
    lists: dict[str, list[Spell]] = {}
    for spells in on_lists({sheets[i].source or "" for i in doubtful}).values():
        for spell in spells:
            lists.setdefault(spell.source, []).append(spell)

    def on_list(sheet: _Sheet) -> int:
        return sum(
            s.joined <= sheet.day and (s.left is None or s.left > sheet.day)
            for s in lists.get(sheet.source or "", ())
        )

    return sure | {i for i in doubtful if third(i, on_list(sheets[i]))}
