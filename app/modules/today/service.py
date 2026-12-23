"""The day of a coach: the trainings of today, one training with its athletes, and the
marks. Everything is read and written through ``AttendanceService``, so the rights, the
member clubs of the coach and the change log are those of the attendance sheet."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import savepoint
from app.core.errors import ValidationFailed
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.tenancy import NotFound
from app.core.ui import module_hidden, shown
from app.modules.athletes.extensions import (
    DAY_TRAINING,
    TRAINING_ACTION,
    AthleteFlag,
    DayTraining,
    DayTrainings,
    TrainingAction,
    TrainingRef,
)
from app.modules.athletes.flags import athlete_flags
from app.modules.athletes.models import Athlete, MemberClub
from app.modules.attendance import qr
from app.modules.attendance.extensions import Roster, Training
from app.modules.attendance.models import (
    MARK_SOURCE_QR,
    AttendanceMark,
    AttendanceSession,
    MarkStatus,
)
from app.modules.attendance.service import (
    ATTENDANCE,
    STATUSES,
    AttendanceService,
    closed_key,
    parse_time,
)

PATH = "/today"
UI_START = "ui:today.start"  # "Today" is the coach's start page

# What a scan with the coach's phone can come to.
SCAN_MARKED = "marked"
SCAN_ALREADY = "already"
SCAN_NOT_LISTED = "not_listed"
SCAN_UNKNOWN = "unknown"


def starts_here(session: Session, ctx: ClubContext) -> bool:
    """``HomePage.when``: the setting says so for this coach, the page would open, and it
    could have a training on it. A coach who may not read the schedule starts on the
    dashboard as before."""
    if not shown(session, ctx.actor, UI_START):
        return False
    perms = PermissionService(session, ctx.actor)
    return perms.can_read(ATTENDANCE) and TodayService(session, ctx, perms).has_trainings()


@dataclass
class Row:
    athlete: Athlete
    status: str | None  # None: not marked yet
    scanned: bool = False
    flags: list[AthleteFlag] = field(default_factory=list)


@dataclass
class Extra:
    """A training that is not on a group's schedule (a private one) and who comes to it.
    It opens on the page of its own module, where it is marked too."""

    training: DayTraining
    rows: list[Row]


@dataclass
class Sheet:
    """One training of today with everybody on its list."""

    training: Training
    roster: Roster
    day: date
    session: AttendanceSession | None
    rows: list[Row]
    can_mark: bool

    def count(self, status: str | None) -> int:
        return sum(1 for r in self.rows if r.status == status)

    @property
    def present(self) -> int:
        return self.count(MarkStatus.PRESENT.value)

    @property
    def unmarked(self) -> int:
        return self.count(None)

    def row(self, athlete_id: str) -> Row:
        for r in self.rows:
            if r.athlete.id == athlete_id:
                return r
        raise NotFound(f"Athlete {athlete_id}")


@dataclass(frozen=True)
class Action:
    key: str
    label_key: str
    icon: str
    href: str


class TodayService:
    def __init__(self, session: Session, ctx: ClubContext, perms: PermissionService) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.attendance = AttendanceService(session, ctx, perms)

    # ---- reading ------------------------------------------------------------------------

    def trainings(self) -> list[Training]:
        """Today's trainings the viewer may see, the viewer's own first. The number of
        those present is read here: the schedule leaves it out when the attendance page
        is hidden from the viewer, and this page is not that one."""
        self.perms.require(f"{ATTENDANCE}.read")
        day = self.ctx.today()
        found = [
            replace(t, present=None) for t in self.attendance.trainings(day, every=True) if t.source
        ]
        marked = {
            (s.source, s.start_time.strftime("%H:%M") if s.start_time else "")
            for s in self.session.scalars(
                self.attendance.repo.query().where(
                    AttendanceSession.held_on == day,
                    AttendanceSession.source.in_({t.source for t in found}),
                )
            )
        }
        return [
            self._counted(t, day) if t.closed is None and (t.source, t.time) in marked else t
            for t in found
        ]

    def _day_sources(self) -> list[DayTrainings]:
        access = ModuleAccess(self.session, self.ctx.club_id)
        return [
            item
            for module, item in registry.extensions(DAY_TRAINING)
            if isinstance(item, DayTrainings) and access.is_enabled(module, self.ctx.actor.role)
        ]

    def has_trainings(self) -> bool:
        """Could the viewer have a training on this page, whatever the day: may read the
        schedule of the groups, or gives private trainings."""
        return self.attendance.has_schedule() or any(
            s.allowed(self.session, self.ctx) for s in self._day_sources()
        )

    def extras(self, t: Any) -> list[Extra]:
        """The viewer's own trainings of today outside the groups, with the same badges
        next to the athletes as on the page of a group's training."""
        self.perms.require(f"{ATTENDANCE}.read")
        day = self.ctx.today()
        found = [d for s in self._day_sources() for d in s.find(self.session, self.ctx, day)]
        ids = list(dict.fromkeys(a.id for d in found if not d.off for a in d.athletes))
        flags = athlete_flags(
            self.session, self.ctx, self.perms, ids, t, day, training=True, today=True
        )
        return [
            Extra(d, [Row(a, None, flags=[] if d.off else flags.get(a.id, [])) for a in d.athletes])
            for d in found
        ]

    def _counted(self, t: Training, day: date) -> Training:
        """A marked training with the numbers its own page shows: whoever has a mark is on
        that list after leaving the group too, a deleted athlete is not."""
        roster = self.attendance.source_roster(t.source, day)
        existing = self._existing(roster, t.source, t.time) if roster is not None else None
        if roster is None or existing is None:
            return replace(t, present=None)
        listed = self.attendance.roster(
            roster.member_club_id, roster.discipline_id, existing, roster.athlete_ids
        )
        came = {m.athlete_id for m in existing.marks if m.status == MarkStatus.PRESENT.value}
        return replace(t, present=sum(1 for a in listed if a.id in came), total=len(listed))

    def _training(self, source: str, time: str) -> tuple[Training, Roster]:
        """The training of today by its group and hour. Anything that is not on today's
        schedule of the viewer is not found, whatever the request says."""
        self.perms.require(f"{ATTENDANCE}.read")
        day = self.ctx.today()
        found = [
            t
            for t in self.attendance.trainings(day, every=True)
            if t.source and t.source == source and t.time == time
        ]
        # A cancelled training may leave its hour to another one of the group moved there:
        # the hour then means the one that takes place.
        found.sort(key=lambda t: t.closed is not None)
        roster = self.attendance.source_roster(source, day) if found else None
        if roster is not None:
            return found[0], roster
        raise NotFound(f"Training {source} {time}")

    def sheet(self, source: str, time: str, t: Any) -> Sheet:
        training, roster = self._training(source, time)
        day = self.ctx.today()
        existing = self._existing(roster, source, time)
        athletes = self.attendance.roster(
            roster.member_club_id, roster.discipline_id, existing, roster.athlete_ids
        )
        marks = {m.athlete_id: m for m in existing.marks} if existing else {}
        flags = athlete_flags(
            self.session,
            self.ctx,
            self.perms,
            [a.id for a in athletes],
            t,
            day,
            training=True,
            today=True,
        )
        rows = []
        for a in athletes:
            mark = marks.get(a.id)
            rows.append(
                Row(
                    a,
                    mark.status if mark else None,
                    mark is not None and mark.source == MARK_SOURCE_QR,
                    flags.get(a.id, []),
                )
            )
        return Sheet(
            training,
            roster,
            day,
            existing,
            rows,
            can_mark=training.closed is None
            and self.attendance.decision(existing) != Decision.DENY,
        )

    def _existing(self, roster: Roster, source: str, time: str) -> AttendanceSession | None:
        return self.attendance.find(
            roster.member_club_id, self.ctx.today(), roster.discipline_id, parse_time(time), source
        )

    def actions(self, sheet: Sheet) -> list[Action]:
        """Quick actions other modules offer for this training, those the viewer may use."""
        access = ModuleAccess(self.session, self.ctx.club_id)
        actor = self.ctx.actor
        ref = TrainingRef(
            source=sheet.training.source,
            member_club_id=sheet.roster.member_club_id,
            day=sheet.day,
            time=sheet.training.time,
            off=sheet.training.closed is not None,
        )
        found: list[tuple[int, Action]] = []
        for module, item in registry.extensions(TRAINING_ACTION):
            if (
                isinstance(item, TrainingAction)
                and access.is_enabled(module, actor.role)
                and not module_hidden(self.session, actor, module)
                and self.perms.can(item.permission)
            ):
                href = item.href(ref)
                if href:
                    found.append((item.order, Action(item.key, item.label_key, item.icon, href)))
        return [a for _order, a in sorted(found, key=lambda x: (x[0], x[1].key))]

    # ---- marking ------------------------------------------------------------------------

    def mark(self, source: str, time: str, athlete_id: str, status: str, day: date | None) -> None:
        """One tap: this athlete's mark. The first one starts the record of the training."""
        self._write(source, time, day, lambda _existing, _ids: {athlete_id: status})

    def mark_rest(self, source: str, time: str, status: str, day: date | None) -> None:
        """Everybody who has no mark yet gets this one."""

        def rest(existing: AttendanceSession | None, ids: list[str]) -> dict[str, str]:
            marked = {m.athlete_id for m in existing.marks} if existing else set()
            return {i: status for i in ids if i not in marked}

        self._write(source, time, day, rest)

    def _write(
        self,
        source: str,
        time: str,
        day: date | None,
        choose: Callable[[AttendanceSession | None, list[str]], dict[str, str]],
        *,
        mark_source: str | None = None,
    ) -> dict[str, str]:
        """Write the marks ``choose`` picks (told the record of the training and who is on
        its list). A coach taps faster than the server answers, and two coaches may mark
        one training: two requests must not each find "no record yet" and start one. So
        the write lock is taken before anything is read (``savepoint`` on SQLite, the row
        of the member club on PostgreSQL: the one an entrance device locks, and no other,
        or the two would wait for each other), and what the request read before it is read again."""
        self.perms.require(f"{ATTENDANCE}.read")
        with savepoint(self.session):
            today = self.ctx.today()
            if day is not None and day != today:  # the page was left open overnight
                raise ValidationFailed({"day": "today.error.day"})
            training, roster = self._training(source, time)
            if training.closed is not None:  # cancelled or moved while the page was open
                raise ValidationFailed({"source": closed_key(training.closed)})
            self.session.scalar(
                select(MemberClub.id)
                .where(MemberClub.id == roster.member_club_id)
                .with_for_update()
            )
            # Only what is written here: the signed-in user's session stays loaded for the
            # page that a refusal shows after this database session is closed.
            for row in list(self.session.identity_map.values()):
                if isinstance(row, AttendanceSession | AttendanceMark):
                    self.session.expire(row)
            existing = self._existing(roster, source, time)
            if self.attendance.decision(existing) == Decision.DENY:
                raise PermissionDenied(f"{ATTENDANCE}.{'update' if existing else 'create'}")
            listed = self.attendance.roster(
                roster.member_club_id, roster.discipline_id, existing, roster.athlete_ids
            )
            marks = choose(existing, [a.id for a in listed])
            if marks:
                raw = {
                    "held_on": today.isoformat(),
                    "source": source,
                    "start_time": time,
                    "marks": marks,
                }
                self.attendance.save(raw, existing, today=today, mark_source=mark_source)
        return marks

    # ---- the QR code of an athlete, read by the coach's phone ------------------------------

    def scan(self, source: str, time: str, code: object, day: date | None) -> tuple[str, str]:
        """An athlete's card before the coach's camera: "present" at this training. Returns
        the result and the athlete's name; a name only of somebody on this list. The coach
        is standing there, so a scan also corrects an earlier "absent"."""
        result, name = SCAN_UNKNOWN, ""

        def scanned(existing: AttendanceSession | None, ids: list[str]) -> dict[str, str]:
            nonlocal result, name
            athlete_id = qr.athlete_of_code(self.session, self.ctx, code)
            if athlete_id is None:
                return {}
            if athlete_id not in ids:
                result = SCAN_NOT_LISTED
                return {}
            athlete = self.session.get(Athlete, athlete_id)
            name = athlete.full_name if athlete is not None else ""
            mark: AttendanceMark | None = next(
                (m for m in (existing.marks if existing else []) if m.athlete_id == athlete_id),
                None,
            )
            if mark is not None and mark.status == MarkStatus.PRESENT.value:
                result = SCAN_ALREADY
                return {}
            result = SCAN_MARKED
            return {athlete_id: MarkStatus.PRESENT.value}

        self._write(source, time, day, scanned, mark_source=MARK_SOURCE_QR)
        if result in (SCAN_MARKED, SCAN_ALREADY):  # the phone that shows the code folds it
            told = qr.MARKED if result == SCAN_MARKED else qr.ALREADY
            athlete_id = qr.athlete_of_code(self.session, self.ctx, code)
            outcome = qr.ScanOutcome(told, start=time, athlete_id=athlete_id)
            qr.remember_scan(self.session, self.ctx.club_id, outcome)
        if result == SCAN_MARKED:  # the scanners at the entrance respect a later correction
            _training, roster = self._training(source, time)
            sheet = self._existing(roster, source, time)
            if sheet is not None:
                counted = replace(outcome, session_id=sheet.id)
                qr.record_by_person(self.session, self.ctx, roster.member_club_id, counted)
        return result, name


__all__ = ["PATH", "STATUSES", "UI_START", "Action", "Row", "Sheet", "TodayService", "starts_here"]
