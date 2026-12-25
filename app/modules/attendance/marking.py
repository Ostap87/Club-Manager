"""The marking sheet: one training (or one list of a member club) of any day, and the marks
written to it a tap at a time.

The pages of this module and the page "Today" (``app.modules.today``) show and write the
same sheet. Everything is read and written through ``AttendanceService``, so the rights,
the member clubs of the coach and the change log are those of the journal. Nobody is
present until somebody says so: an athlete without a mark has no record at all, and
statistics and memberships count records only."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, time
from typing import Any
from urllib.parse import urlencode

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import savepoint
from app.core.errors import ValidationFailed
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.tenancy import NotFound
from app.core.ui import blocked_path, module_hidden
from app.modules.athletes.extensions import AthleteFlag
from app.modules.athletes.flags import athlete_flags, held
from app.modules.athletes.models import Athlete
from app.modules.attendance.extensions import (
    ABSENCE_NOTICE,
    TAB,
    AbsenceNotice,
    AttendanceTab,
    Closed,
    Roster,
    Training,
)
from app.modules.attendance.models import (
    MARK_SOURCE_QR,
    AttendanceMark,
    AttendanceSession,
    MarkStatus,
)
from app.modules.attendance.service import (
    ATTENDANCE,
    EARLY,
    STATUSES,
    AttendanceService,
    closed_key,
    lock_marks,
    parse_date,
    parse_time,
    too_early,
    training_closed,
)

ROOT = "/attendance"
DAY = f"{ROOT}/day"
JOURNAL = f"{ROOT}/sessions"
# What a button sends to take a mark back.
UNMARK = "none"

# Apostrophes people type instead of the plain one: right single quote, modifier letter
# apostrophe, backtick.
_APOSTROPHES = {0x2019: "'", 0x02BC: "'", 0x60: "'"}


def name_key(name: str) -> str:
    """A name as the search box of the sheet compares it (the box folds what is typed
    the same way)."""
    return " ".join(name.casefold().translate(_APOSTROPHES).split())


def _hhmm(start: time | None) -> str:
    return start.strftime("%H:%M") if start else ""


@dataclass(frozen=True)
class SheetKey:
    """Which sheet: a recorded one by its id, the training of a source (a group) by the day
    and the hour, or the athletes of a member club (and a discipline) on a day."""

    day: date
    source: str = ""
    time: str = ""
    club: str = ""
    discipline: str = ""
    session: str = ""

    @classmethod
    def read(cls, raw: Any, today: date) -> SheetKey:
        """From the parameters of an address or the fields of a form. An unreadable day is
        today's for an address; a form says which day it means (``day_of``)."""

        def text(name: str, size: int) -> str:
            return str(raw.get(name) or "").strip()[:size]

        return cls(
            day=parse_date(raw.get("date")) or today,
            source=text("source", 65),
            # Something unreadable stays as it is, to be refused (``_target``).
            time=_hhmm(parse_time(raw.get("time"))) or text("time", 26),
            club=text("club", 26),
            discipline=text("discipline", 26),
            session=text("session", 26),
        )

    @property
    def chosen(self) -> bool:
        return bool(self.session or self.source or self.club)

    def fields(self) -> dict[str, str]:
        """The parameters that name this sheet, for an address or a form."""
        if self.session:
            return {"session": self.session}
        what = (
            {"source": self.source, "time": self.time}
            if self.source
            else {"club": self.club, "discipline": self.discipline}
        )
        return {k: v for k, v in {**what, "date": self.day.isoformat()}.items() if v}

    def href(self) -> str:
        return f"{ROOT}?{urlencode(self.fields())}"


HELD_NOTICE = "notice"
HELD_TRAINING = "training"
HELD_ELSEWHERE = "elsewhere"


@dataclass
class Rest:
    """What a mark for everybody left did not give to everybody: (athlete id, why)."""

    left: list[tuple[str, str]] = field(default_factory=list)  # no mark, the coach decides
    # May not train: a valid reason instead of "absent".
    excused: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class Row:
    athlete: Athlete
    status: str | None  # None: not marked yet
    scanned: bool = False
    flags: list[AthleteFlag] = field(default_factory=list)
    # What the athlete (or a parent) said beforehand: the reason in words.
    notice: str = ""
    # Whom «the rest are present» does not decide about: ``HELD_NOTICE`` (nor does «the
    # rest are absent»), ``HELD_TRAINING`` (that one gives a valid reason) or
    # ``HELD_ELSEWHERE`` (present on a sheet of another group or of the member club
    # that day, unless the coach says to mark them too). ``why`` may be empty
    # when the viewer has no right to the reason.
    held: str = ""
    why: str = ""
    # Present on another sheet of the same day already: "18:00, <the group or the list>".
    # A second "present" uses up a second training of the membership; two trainings in a
    # day happen, so it is shown and not refused.
    elsewhere: str = ""

    @property
    def search(self) -> str:
        return name_key(self.athlete.full_name)


@dataclass
class Sheet:
    key: SheetKey
    training: Training  # the words of the head; ``training.closed``: it does not take place
    day: date
    session: AttendanceSession | None
    rows: list[Row]
    can_mark: bool
    # The marks of a past day go to the administrator for approval, all together: they are
    # chosen on the page and sent with one button.
    proposes: bool = False

    def count(self, status: str | None) -> int:
        return sum(1 for r in self.rows if r.status == status)

    @property
    def present(self) -> int:
        return self.count(MarkStatus.PRESENT.value)

    @property
    def unmarked(self) -> int:
        return self.count(None)

    @property
    def left(self) -> list[Row]:
        """Whom «the rest are present» leaves alone."""
        return [r for r in self.held if r.status is None]

    @property
    def held(self) -> list[Row]:
        """The same, whether marked by now or not: a mark can be taken back."""
        return [r for r in self.rows if r.held]

    @property
    def rest(self) -> int:
        """How many it would mark."""
        return self.unmarked - len(self.left)

    @property
    def note(self) -> str:
        return (self.session.note or "") if self.session is not None else ""

    def row(self, athlete_id: str) -> Row:
        for r in self.rows:
            if r.athlete.id == athlete_id:
                return r
        raise NotFound(f"Athlete {athlete_id}")


@dataclass
class _Target:
    """A key looked up: whose list it is and what is recorded."""

    club_id: str
    discipline_id: str | None
    source: str | None
    day: date
    start: time | None
    listed: Roster | None
    existing: AttendanceSession | None


Choose = Callable[[AttendanceSession | None, list[str]], dict[str, str]]


class MarkingService:
    def __init__(self, session: Session, ctx: ClubContext, perms: PermissionService) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.attendance = AttendanceService(session, ctx, perms)

    # ---- reading ------------------------------------------------------------------------

    def _target(self, key: SheetKey) -> _Target:
        self.perms.require(f"{ATTENDANCE}.read")
        svc = self.attendance
        if key.session:
            s = svc.get(key.session)
            listed = svc.source_roster(s.source, s.held_on)
            return _Target(
                s.member_club_id, s.discipline_id, s.source, s.held_on, s.start_time, listed, s
            )
        if too_early(key.day):
            raise ValidationFailed({"date": EARLY})
        if key.source:
            listed = svc.source_roster(key.source, key.day)
            if listed is None:
                raise NotFound(key.source)
            club_id, discipline_id = listed.member_club_id, listed.discipline_id
            start, source = parse_time(key.time), key.source
            if start is None and key.time:  # not "no hour": that is another sheet
                raise ValidationFailed({"time": "attendance.error.time"})
            start = parse_time(_hhmm(start))  # the hour and the minutes, nothing more
        else:
            if key.club not in {c.id for c in svc.clubs()}:
                raise NotFound(f"MemberClub {key.club}")
            club_id, discipline_id = key.club, key.discipline or None
            listed, start, source = None, None, None
        existing = svc.find(club_id, key.day, discipline_id, start, source)
        if existing is not None:  # recorded with the discipline the group had then
            discipline_id = existing.discipline_id
        return _Target(club_id, discipline_id, source, key.day, start, listed, existing)

    def _athletes(self, t: _Target) -> list[Athlete]:
        only = self.attendance.only_of(t.source, t.listed)
        return self.attendance.roster(t.club_id, t.discipline_id, t.existing, only)

    def _training(self, t: _Target, closed: Closed | None) -> Training:
        """What the head of the sheet says about the training."""
        start = _hhmm(t.start)
        if t.listed is not None:
            for x in self.attendance.trainings(t.day, every=True):
                if x.source == t.source and x.time == start and (x.closed is None) != bool(closed):
                    return x
            return Training(t.listed.label, "", start, source=t.source or "", closed=closed)
        clubs = {c.id: c.label for c in self.attendance.clubs()}
        disciplines = {d.id: d.name for d in self.attendance.disciplines()}
        return Training(
            clubs.get(t.club_id, ""),
            "",
            start,
            note=disciplines.get(t.discipline_id or "", ""),
            source=t.source or "",
            closed=closed,
        )

    def _notices(self, t: _Target, ids: list[str]) -> dict[str, str]:
        if not t.source or not ids:
            return {}
        access = ModuleAccess(self.session, self.ctx.club_id)
        out: dict[str, str] = {}
        for module, item in registry.extensions(ABSENCE_NOTICE):
            if isinstance(item, AbsenceNotice) and access.is_enabled(module, self.ctx.actor.role):
                found = item.reasons(
                    self.session, self.ctx.club_id, t.source, t.day, _hhmm(t.start), ids
                )
                out.update({i: reason for i, reason in found.items() if i in ids})
        return out

    def _elsewhere(
        self, target: _Target, ids: list[str], t: Any
    ) -> tuple[dict[str, str], set[str]]:
        """Who of ``ids`` is marked present on another sheet of the same day, and where:
        "18:00, <the group>" or the list of a member club. The door's scanner marks the
        group's sheet and a coach may mark the same child on the list of the club: each
        mark uses up a training. One query for the whole sheet, and the name of each
        other sheet is looked up once.

        The second value: whom «the rest are present» asks about. Not those whose other
        mark is on another hour of this very group: two trainings of one group in a day
        are real, and a question asked every time is answered without reading. Only a
        sheet of another source (another group, the list of a member club) may be the
        same visit written twice."""
        if not ids:
            return {}, set()
        stmt = (
            select(
                AttendanceMark.athlete_id,
                AttendanceSession.start_time,
                AttendanceSession.source,
                AttendanceSession.member_club_id,
            )
            .join(AttendanceSession, AttendanceSession.id == AttendanceMark.session_id)
            .where(
                AttendanceSession.club_id == self.ctx.club_id,
                AttendanceSession.deleted_at.is_(None),
                AttendanceSession.held_on == target.day,
                AttendanceMark.status == MarkStatus.PRESENT.value,
            )
            .order_by(AttendanceSession.start_time.nulls_first(), AttendanceSession.id)
        )
        if target.existing is not None:
            stmt = stmt.where(AttendanceSession.id != target.existing.id)
        wanted = set(ids)
        found = [row for row in self.session.execute(stmt) if row[0] in wanted]
        if not found:
            return {}, set()
        clubs = {c.id: c.label for c in self.attendance.clubs()}
        names: dict[tuple[str | None, str], str] = {}
        out: dict[str, list[str]] = {}
        asked: set[str] = set()
        for athlete_id, start, source, club_id in found:
            if not source or source != target.source:
                asked.add(athlete_id)
            if (source, club_id) not in names:
                listed = self.attendance.source_roster(source, target.day) if source else None
                # A group or a member club the viewer has no access to is not named.
                names[source, club_id] = (
                    listed.label
                    if listed is not None
                    else t.gettext("attendance.elsewhere.other")
                    if source
                    else clubs.get(club_id) or t.gettext("attendance.elsewhere.other")
                )
            where = ", ".join(p for p in (_hhmm(start), names[source, club_id]) if p)
            out.setdefault(athlete_id, []).append(where)
        return {athlete_id: "; ".join(places) for athlete_id, places in out.items()}, asked

    def sheet(
        self, key: SheetKey, t: Any, *, training: Training | None = None, today: bool = False
    ) -> Sheet:
        """``training``: the caller has found it on the schedule already; ``today``: the
        page "Today", which shows the flags made for it."""
        target = self._target(key)
        existing, day = target.existing, target.day
        closed = (
            training.closed
            if training is not None
            else training_closed(self.session, self.ctx, target.source, day, target.start)
        )
        # Cancelled and nothing recorded: there is nobody to mark, today's page still tells
        # who was to come.
        athletes = (
            [] if closed is not None and existing is None and not today else self._athletes(target)
        )
        ids = [a.id for a in athletes]
        marks = {m.athlete_id: m for m in existing.marks} if existing is not None else {}
        flags = athlete_flags(
            self.session, self.ctx, self.perms, ids, t, day, training=True, today=today
        )
        notices = self._notices(target, ids)
        stay = held(self.session, self.ctx, self.perms, ids, t, day)
        elsewhere, asked = self._elsewhere(target, ids, t)
        rows = []
        for a in athletes:
            mark = marks.get(a.id)
            notice = notices.get(a.id, "")
            other = elsewhere.get(a.id, "")
            rows.append(
                Row(
                    a,
                    mark.status if mark is not None else None,
                    mark is not None and mark.source == MARK_SOURCE_QR,
                    flags.get(a.id, []),
                    notice=notice,
                    held=(
                        HELD_NOTICE
                        if a.id in notices
                        else HELD_TRAINING
                        if a.id in stay
                        else HELD_ELSEWHERE
                        if a.id in asked
                        else ""
                    ),
                    why=(
                        t.gettext("attendance.notice.told", reason=notice)
                        if a.id in notices
                        else stay[a.id]
                        if a.id in stay
                        else t.gettext("attendance.elsewhere", where=other)
                        if a.id in asked
                        else ""
                    ),
                    elsewhere=other,
                )
            )
        decision = self.attendance.decision(existing)
        past = day < self.ctx.today()
        return Sheet(
            key,
            training or self._training(target, closed),
            day,
            existing,
            rows,
            can_mark=closed is None and decision != Decision.DENY and day <= self.ctx.today(),
            proposes=decision == Decision.PROPOSE and past,
        )

    # ---- writing ------------------------------------------------------------------------

    def mark(
        self, key: SheetKey, athlete_id: str, status: str, *, was: str = "", **how: Any
    ) -> bool:
        """One tap: this athlete's mark, or none any more (``UNMARK``). The first one
        starts the record of the training. ``was``: the mark on the screen that was tapped
        (``UNMARK``: none; empty: not told). When somebody has changed it since, nothing is
        written and the answer is False: the tap was meant for another mark."""
        fresh = True

        def tap(existing: AttendanceSession | None, ids: list[str]) -> dict[str, str]:
            nonlocal fresh
            if status == UNMARK and athlete_id not in ids:
                raise ValidationFailed({"marks": "attendance.error.athlete"})
            now = next(
                (
                    m.status
                    for m in (existing.marks if existing else [])
                    if m.athlete_id == athlete_id
                ),
                UNMARK,
            )
            if was and was != now:
                fresh = now == status  # somebody did the same: nothing to explain
                return {}
            if status != UNMARK:
                return {athlete_id: status}
            if existing is not None:
                self.attendance.unmark(existing, athlete_id)
            return {}

        self.write(key, tap, **how)
        return fresh

    def mark_rest(
        self, key: SheetKey, status: str, t: Any, *, twice: bool = False, **how: Any
    ) -> Rest:
        """Everybody who has no mark yet gets this one. Whoever said they will not come is
        left for the coach. Whoever may not train now is left too when the mark is
        "present", and gets "excused" when it is "absent". Whoever is present on another
        sheet of the day already is left when the mark is "present", unless the coach
        said to mark them too (``twice``): it would use up a second training."""
        if status not in STATUSES:
            raise ValidationFailed({"marks": "attendance.error.status"})
        done = Rest()

        def rest(existing: AttendanceSession | None, ids: list[str]) -> dict[str, str]:
            target = self._target(key)
            marked = {m.athlete_id for m in existing.marks} if existing is not None else set()
            ids = [i for i in ids if i not in marked]
            told = self._notices(target, ids)
            stay = held(self.session, self.ctx, self.perms, ids, t, target.day)
            ask = status == MarkStatus.PRESENT.value and not twice
            elsewhere, asked = self._elsewhere(target, ids, t) if ask else ({}, set())
            marks: dict[str, str] = {}
            for i in ids:
                if i in told:
                    why = t.gettext("attendance.notice.told", reason=told[i])
                    done.left.append((i, why))
                elif i in stay and status == MarkStatus.PRESENT.value:
                    done.left.append((i, stay[i]))
                elif i in stay and status == MarkStatus.ABSENT.value:
                    done.excused.append((i, stay[i]))
                    marks[i] = MarkStatus.EXCUSED.value
                elif i in asked:
                    why = t.gettext("attendance.elsewhere", where=elsewhere[i])
                    done.left.append((i, why))
                else:
                    marks[i] = status
            return marks

        self.write(key, rest, **how)
        return done

    def write_note(self, key: SheetKey, note: str, **how: Any) -> None:
        """The note of a training that has marks already."""

        def keep(existing: AttendanceSession | None, _ids: list[str]) -> dict[str, str]:
            if existing is None:
                raise ValidationFailed({"note": "attendance.error.note_first"})
            self.attendance.save({"note": note}, existing, today=self.ctx.today(), locked=True)
            return {}

        self.write(key, keep, **how)

    def write(
        self,
        key: SheetKey,
        choose: Choose,
        *,
        check: Callable[[], None] | None = None,
        mark_source: str | None = None,
    ) -> dict[str, str]:
        """Write the marks ``choose`` picks (told the record of the training and who is on
        its list). ``check`` is asked under the lock, before anything else.

        A coach taps faster than the server answers, and two coaches may mark one
        training: two requests must not each find "no record yet" and start one. So the
        write lock is taken before anything is read (``savepoint`` on SQLite, the row of
        the member club on PostgreSQL: ``lock_marks``, the one lock of everything that
        writes a sheet), and what the request read before it is read again."""
        self.perms.require(f"{ATTENDANCE}.read")
        with savepoint(self.session):
            if check is not None:
                check()
            club_id = self._target(key).club_id
            lock_marks(self.session, club_id)
            # Only what is written here: the signed-in user's session stays loaded for the
            # page that a refusal shows after this database session is closed.
            for row in list(self.session.identity_map.values()):
                if isinstance(row, AttendanceSession | AttendanceMark):
                    self.session.expire(row)
            target = self._target(key)
            closed = training_closed(
                self.session, self.ctx, target.source, target.day, target.start
            )
            if closed is not None:  # cancelled or moved while the page was open
                raise ValidationFailed({"source": closed_key(closed)})
            existing, today = target.existing, self.ctx.today()
            decision = self.attendance.decision(existing)
            if decision == Decision.DENY:
                raise PermissionDenied(f"{ATTENDANCE}.{'update' if existing else 'create'}")
            if target.day > today:
                raise ValidationFailed({"date": "attendance.error.future"})
            if decision == Decision.PROPOSE and target.day < today:
                raise ValidationFailed({"date": "attendance.error.propose_together"})
            marks = choose(existing, [a.id for a in self._athletes(target)])
            if marks:
                raw = {
                    "member_club_id": target.club_id,
                    "discipline_id": target.discipline_id,
                    "held_on": target.day.isoformat(),
                    "source": target.source,
                    "start_time": _hhmm(target.start) or None,
                    "marks": marks,
                }
                self.attendance.save(
                    raw, existing, today=today, mark_source=mark_source, locked=True
                )
        return marks


# ---- the tabs of the section -----------------------------------------------------------------


@dataclass(frozen=True)
class Tab:
    key: str
    label_key: str
    href: str


def _contributed(session: Session, ctx: ClubContext) -> list[AttendanceTab]:
    access = ModuleAccess(session, ctx.club_id)
    found = [
        item
        for module, item in registry.extensions(TAB)
        if isinstance(item, AttendanceTab)
        and access.is_enabled(module, ctx.actor.role)
        and not module_hidden(session, ctx.actor, module)
        and not blocked_path(session, ctx.actor, item.href)
        and (item.when is None or item.when(session, ctx))
    ]
    return sorted(found, key=lambda x: (x.order, x.key))


def tabs(session: Session, ctx: ClubContext) -> list[Tab]:
    """The pages of «Відвідуваність» this person has, in their order."""
    out = [Tab(x.key, x.label_key, x.href) for x in _contributed(session, ctx)]
    access = ModuleAccess(session, ctx.club_id)
    if access.is_enabled("attendance", ctx.actor.role) and not blocked_path(
        session, ctx.actor, ROOT
    ):
        out += [
            # Next to «Сьогодні» it is the other day; alone it is the way to every one.
            Tab("day", "attendance.tab.other_day" if out else "attendance.tab.day", DAY),
            Tab("journal", "attendance.tab.journal", JOURNAL),
        ]
    return out


def own_address(session: Session, ctx: ClubContext, key: SheetKey) -> str | None:
    """The address of this sheet on another module's tab (today's training)."""
    if key.session or not key.source:
        return None
    return next(
        (
            href
            for x in _contributed(session, ctx)
            if x.sheet is not None
            and (href := x.sheet(session, ctx, key.source, key.day, key.time))
        ),
        None,
    )
