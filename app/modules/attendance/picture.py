"""How one athlete has been coming: the figures, the bars and the calendar of a period, for
the profile, the cabinet and the API.

What is counted is a **day**, not a sheet: somebody marked present twice in a day came that
day once, and a training written on two sheets (``AttendanceSession.twin``) is one training.
The rules:

* A day with a "present" mark is a day attended, whatever another sheet of the day says.
* Without one, an "absent" mark makes it a day missed, unless the day is a pause
  (``athlete.pauses``: a frozen membership); then it is only not counted.
* Only "excused" marks: a day with a good reason, not counted against the athlete.
* A cancelled or moved training has no marks on its old day (the sheet refuses them), so it
  is nobody's absence. No mark at all says nothing.
* The share is the days attended of the days attended and missed.
* Private trainings are a line of their own and change none of these figures.
"""

from __future__ import annotations

import calendar
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, time, timedelta
from typing import Any
from urllib.parse import urlencode

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.training import pause_days, private_visits
from app.modules.attendance.models import AttendanceMark, AttendanceSession, MarkStatus
from app.modules.attendance.service import MIN_DAY, months_back, parse_date

VIEWS = ("chart", "calendar", "numbers")
PERIODS = ("month", "quarter", "season", "year", "dates")
SCALES = ("week", "month")
DEFAULT_PERIOD = "quarter"
SEASON_MONTH = 9  # a sports season begins on 1 September
MAX_MONTHS = 36  # of own dates
MAX_WEEKS = 27  # more bars than that are drawn by months only
CALENDAR_MONTHS = 12

PRESENT, ABSENT, EXCUSED = MarkStatus.PRESENT, MarkStatus.ABSENT, MarkStatus.EXCUSED
PAUSED = "paused"
# Two sheets of one training that disagree: the athlete was seen there.
_WEIGHT = {PRESENT.value: 0, EXCUSED.value: 1, ABSENT.value: 2}


@dataclass(frozen=True)
class Query:
    """What the person chose; anything that makes no sense falls back to the default."""

    view: str
    period: str
    by: str
    first: date
    last: date
    cut: bool = False  # own dates longer than ``MAX_MONTHS``: the later part is shown

    def href(self, base: str, **change: str) -> str:
        """The address of the same picture with one thing changed."""
        params = {"view": self.view, "period": self.period, "by": self.by}
        if self.period == "dates" and change.get("period", "dates") == "dates":
            params |= {"from": self.first.isoformat(), "to": self.last.isoformat()}
        elif "period" in change:
            params.pop("by")  # the scale that suits the new period
        params |= change
        return f"{base}{'&' if '?' in base else '?'}{urlencode(params)}"

    @property
    def weeks_fit(self) -> bool:
        return (self.last - self.first).days // 7 < MAX_WEEKS


def _one_of(value: str | None, allowed: tuple[str, ...], default: str) -> str:
    return value if value in allowed else default


def ask(params: Mapping[str, Any], today: date) -> Query:
    period = _one_of(params.get("period"), PERIODS, DEFAULT_PERIOD)
    first, last, cut = months_back(today, 2), today, False
    if period == "month":
        first = months_back(today, 0)
    elif period == "season":
        first = date(today.year - (today.month < SEASON_MONTH), SEASON_MONTH, 1)
    elif period == "year":
        first = months_back(today, 11)
    elif period == "dates":
        given = [parse_date(params.get(k)) for k in ("from", "to")]
        known = [min(max(d, MIN_DAY), today) if d else None for d in given]
        last = known[1] or today
        first = known[0] or months_back(last, 2)  # only the end is given: three months to it
        first, last = min(first, last), max(first, last)
        earliest = months_back(last, MAX_MONTHS - 1)
        cut = first < earliest
        first = max(first, earliest)
    q = Query(
        view=_one_of(params.get("view"), VIEWS, "chart"),
        period=period,
        by="month",
        first=first,
        last=last,
        cut=cut,
    )
    default = "month" if period in ("season", "year") or not q.weeks_fit else "week"
    by = _one_of(params.get("by"), SCALES, default) if q.weeks_fit else "month"
    return Query(q.view, q.period, by, q.first, q.last, q.cut)


@dataclass(frozen=True)
class Day:
    on: date
    status: str | None = None  # a mark, ``paused``, or None: only a private training
    trainings: int = 0  # attended, without the private ones
    private: int = 0


@dataclass(frozen=True)
class Figures:
    attended: int = 0  # days
    missed: int = 0
    excused: int = 0
    paused: int = 0
    trainings: int = 0
    private: int = 0

    @property
    def counted(self) -> int:
        return self.attended + self.missed

    @property
    def pct(self) -> int | None:
        """100 only without a missed day, 0 only without an attended one."""
        if not self.attended or not self.missed:
            return 100 if self.attended else 0 if self.missed else None
        return min(max(round(100 * self.attended / self.counted), 1), 99)


def figures(days: Iterable[Day]) -> Figures:
    n = dict.fromkeys((PRESENT.value, ABSENT.value, EXCUSED.value, PAUSED), 0)
    trainings = private = 0
    for d in days:
        if d.status:
            n[d.status] += 1
        trainings += d.trainings
        private += d.private
    return Figures(
        n[PRESENT.value], n[ABSENT.value], n[EXCUSED.value], n[PAUSED], trainings, private
    )


@dataclass(frozen=True)
class Bar:
    first: date
    last: date
    figures: Figures
    # Percent of the widest bar.
    attended: float = 0
    missed: float = 0


@dataclass(frozen=True)
class Month:
    first: date
    weeks: list[list[Day | None]]  # Monday first; None: outside the month or chosen dates
    empty: bool


@dataclass(frozen=True)
class Picture:
    q: Query
    figures: Figures
    days: dict[date, Day]
    last_visit: date | None  # ever, not only in the period
    ever: bool  # the athlete has at least one mark
    bars: list[Bar] = field(default_factory=list)
    months: list[Month] = field(default_factory=list)
    months_cut: bool = False


def _key(row: Any) -> tuple[Any, ...]:
    """The training a sheet is of (``service.same_training``): two sheets with one key are
    one training written twice."""
    return (
        row.held_on,
        row.member_club_id,
        row.start_time or time.min,
        row.start_time is None,
        row.source or "",
        "" if row.source else row.discipline_id or "",
    )


def _days(
    session: Session,
    club_id: str,
    athlete_id: str,
    q: Query,
    viewer: ClubContext | None,
) -> dict[date, Day]:
    rows = session.execute(
        select(
            AttendanceSession.held_on,
            AttendanceSession.member_club_id,
            AttendanceSession.start_time,
            AttendanceSession.source,
            AttendanceSession.discipline_id,
            AttendanceMark.status,
        )
        .join(AttendanceMark, AttendanceMark.session_id == AttendanceSession.id)
        .where(
            AttendanceSession.club_id == club_id,
            AttendanceSession.deleted_at.is_(None),
            AttendanceSession.held_on >= q.first,
            AttendanceSession.held_on <= q.last,
            AttendanceMark.athlete_id == athlete_id,
        )
    )
    trainings: dict[tuple[Any, ...], str] = {}
    for row in rows:
        key = _key(row)
        known = trainings.get(key)
        if known is None or _WEIGHT[row.status] < _WEIGHT[known]:
            trainings[key] = row.status
    by_day: dict[date, list[str]] = {}
    for key, status in trainings.items():
        by_day.setdefault(key[0], []).append(status)
    paused, named = pause_days(session, club_id, viewer, athlete_id, q.first, q.last)
    private: dict[date, int] = {}
    for visit in private_visits(session, club_id, viewer, athlete_id, q.first, q.last):
        private[visit.on] = private.get(visit.on, 0) + 1
    out: dict[date, Day] = {}
    for on in sorted(by_day.keys() | private.keys()):
        marks = by_day.get(on, [])
        status: str | None = None
        if PRESENT.value in marks:
            status = PRESENT.value
        elif ABSENT.value in marks:
            # To those who may not read the memberships it is a day with a valid reason: the
            # share is the same, and nothing says that there was a freeze.
            missed_free = PAUSED if named else EXCUSED.value
            status = missed_free if on in paused else ABSENT.value
        elif marks:
            status = EXCUSED.value
        out[on] = Day(on, status, marks.count(PRESENT.value), private.get(on, 0))
    return out


def _next_month(first: date) -> date:
    return (first.replace(day=1) + timedelta(days=32)).replace(day=1)


def _bars(q: Query, days: Mapping[date, Day]) -> list[Bar]:
    spans, first = [], q.first
    while first <= q.last:
        after = (
            first + timedelta(days=7 - first.weekday()) if q.by == "week" else _next_month(first)
        )
        spans.append((first, min(after - timedelta(days=1), q.last)))
        first = after
    drawn = [(a, b, figures(d for on, d in days.items() if a <= on <= b)) for a, b in spans]
    top = max((f.counted for _a, _b, f in drawn), default=0) or 1
    return [
        Bar(a, b, f, round(100 * f.attended / top, 1), round(100 * f.missed / top, 1))
        for a, b, f in reversed(drawn)
    ]


def _months(q: Query, days: Mapping[date, Day]) -> tuple[list[Month], bool]:
    """The newest month first, a year of them at most."""

    def shown(d: date) -> bool:
        """Days outside chosen dates are left out: they would look like days without a
        mark. The other periods end today, and the rest of the month is drawn."""
        return d >= q.first and (q.period != "dates" or d <= q.last)

    out: list[Month] = []
    first = q.last.replace(day=1)
    while first >= q.first.replace(day=1) and len(out) < CALENDAR_MONTHS:
        weeks = [
            [days.get(d, Day(d)) if d.month == first.month and shown(d) else None for d in week]
            for week in calendar.Calendar().monthdatescalendar(first.year, first.month)
        ]
        empty = not any(first <= on < _next_month(first) for on in days)
        out.append(Month(first, weeks, empty))
        first = months_back(first, 1)
    return out, first >= q.first.replace(day=1)


def picture(
    session: Session,
    club_id: str,
    athlete_id: str,
    q: Query,
    viewer: ClubContext | None,
) -> Picture:
    """``viewer``: who looks, for the private trainings and the pauses only (the caller has
    checked the right to the attendance of this athlete); None: the athlete's cabinet."""
    days = _days(session, club_id, athlete_id, q, viewer)
    ever = (
        select(func.max(AttendanceSession.held_on))
        .join(AttendanceMark, AttendanceMark.session_id == AttendanceSession.id)
        .where(
            AttendanceSession.club_id == club_id,
            AttendanceSession.deleted_at.is_(None),
            AttendanceMark.athlete_id == athlete_id,
        )
    )
    last_visit = session.scalar(ever.where(AttendanceMark.status == PRESENT.value))
    months, months_cut = _months(q, days) if q.view == "calendar" else ([], False)
    return Picture(
        q=q,
        figures=figures(days.values()),
        days=days,
        last_visit=last_visit,
        ever=last_visit is not None or session.scalar(ever) is not None,
        bars=_bars(q, days) if q.view == "chart" else [],
        months=months,
        months_cut=months_cut,
    )
