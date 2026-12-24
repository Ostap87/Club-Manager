"""The day of a coach: the trainings of today and one of them with its athletes. The
marking sheet and the marks are the attendance module's (``MarkingService``): this module
says which trainings are today's and adds the private ones, the quick actions and the
scanner of the coach's phone."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Any
from urllib.parse import urlencode

from sqlalchemy.orm import Session

from app.core.clock import club_context
from app.core.context import Actor, ClubContext
from app.core.errors import ValidationFailed
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService
from app.core.tenancy import NotFound
from app.core.ui import module_hidden, shown
from app.modules.athletes.extensions import (
    DAY_TRAINING,
    TRAINING_ACTION,
    DayTraining,
    DayTrainings,
    TrainingAction,
    TrainingRef,
)
from app.modules.athletes.flags import athlete_flags
from app.modules.athletes.models import Athlete
from app.modules.attendance import qr
from app.modules.attendance.extensions import Roster, Training
from app.modules.attendance.marking import MarkingService, Rest, Row, Sheet, SheetKey
from app.modules.attendance.models import (
    MARK_SOURCE_QR,
    AttendanceMark,
    AttendanceSession,
    MarkStatus,
)
from app.modules.attendance.service import (
    ATTENDANCE,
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


def sheet_key(ctx: ClubContext, source: str, time: str) -> SheetKey:
    return SheetKey(ctx.today(), source=source, time=time)


def training_href(source: str, time: str, page: str = "training") -> str:
    return f"{PATH}/{page}?{urlencode({'source': source, 'time': time})}"


def tab_shown(session: Session, ctx: ClubContext) -> bool:
    """``AttendanceTab.when``: could the viewer have a training on this page at all?"""
    perms = PermissionService(session, ctx.actor)
    return perms.can_read(ATTENDANCE) and TodayService(session, ctx, perms).has_trainings()


def useful(session: Session, actor: Actor, perms: PermissionService, _access: ModuleAccess) -> bool:
    """``NavItem.useful``: the same question for the menu."""
    ctx = club_context(session, actor.club_id or "", actor)
    return perms.can_read(ATTENDANCE) and TodayService(session, ctx, perms).has_trainings()


def tab_sheet(session: Session, ctx: ClubContext, source: str, day: date, time: str) -> str | None:
    """``AttendanceTab.sheet``: a training of today has its sheet here."""
    if day != ctx.today():
        return None
    svc = TodayService(session, ctx, PermissionService(session, ctx.actor))
    on_list = any(t.source == source and t.time == time for t in svc.scheduled())
    return training_href(source, time) if on_list else None


def starts_here(session: Session, ctx: ClubContext) -> bool:
    """``HomePage.when``: the setting says so for this coach, the page would open, and it
    could have a training on it. A coach who may not read the schedule starts on the
    dashboard as before."""
    return shown(session, ctx.actor, UI_START) and tab_shown(session, ctx)


@dataclass
class Extra:
    """A training that is not on a group's schedule (a private one) and who comes to it.
    It opens on the page of its own module, where it is marked too."""

    training: DayTraining
    rows: list[Row]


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
        self.marking = MarkingService(session, ctx, perms)
        self.attendance = self.marking.attendance

    # ---- reading ------------------------------------------------------------------------

    def scheduled(self) -> list[Training]:
        """The trainings on today's schedule of the viewer."""
        return [t for t in self.attendance.trainings(self.ctx.today(), every=True) if t.source]

    def upcoming(self) -> tuple[date, list[Training]] | None:
        """The next day within a week with trainings, for a day that has none."""
        for ahead in range(1, 8):
            day = self.ctx.today() + timedelta(days=ahead)
            found = [
                t for t in self.attendance.trainings(day, every=True) if t.source and not t.closed
            ]
            if found:
                return day, found
        return None

    def trainings(self) -> list[Training]:
        """Today's trainings the viewer may see, the viewer's own first. The number of
        those present is read here: the schedule leaves it out when the attendance page
        is hidden from the viewer, and this page is not that one."""
        self.perms.require(f"{ATTENDANCE}.read")
        day = self.ctx.today()
        found = [replace(t, present=None) for t in self.scheduled()]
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
        if roster is None or existing is None or not existing.marks:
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
        found = [t for t in self.scheduled() if t.source == source and t.time == time]
        # A cancelled training may leave its hour to another one of the group moved there:
        # the hour then means the one that takes place.
        found.sort(key=lambda t: t.closed is not None)
        roster = self.attendance.source_roster(source, day) if found else None
        if roster is not None:
            return found[0], roster
        raise NotFound(f"Training {source} {time}")

    def sheet(self, source: str, time: str, t: Any) -> Sheet:
        training, _roster = self._training(source, time)
        return self.marking.sheet(
            sheet_key(self.ctx, source, time), t, training=training, today=True
        )

    def _existing(self, roster: Roster, source: str, time: str) -> AttendanceSession | None:
        return self.attendance.find(
            roster.member_club_id, self.ctx.today(), roster.discipline_id, parse_time(time), source
        )

    def actions(self, sheet: Sheet) -> list[Action]:
        """Quick actions other modules offer for this training, those the viewer may use."""
        access = ModuleAccess(self.session, self.ctx.club_id)
        actor = self.ctx.actor
        source = sheet.training.source
        roster = self.attendance.source_roster(source, sheet.day)
        ref = TrainingRef(
            source=source,
            member_club_id=roster.member_club_id if roster is not None else "",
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

    def mark(
        self,
        source: str,
        time: str,
        athlete_id: str,
        status: str,
        day: date | None,
        was: str = "",
    ) -> bool:
        """One tap: this athlete's mark, or none any more; see ``MarkingService.mark``."""
        return self.marking.mark(
            sheet_key(self.ctx, source, time),
            athlete_id,
            status,
            was=was,
            check=self._check(source, time, day),
        )

    def mark_rest(
        self, source: str, time: str, status: str, day: date | None, t: Any, twice: bool = False
    ) -> Rest:
        """Everybody who has no mark yet gets this one; see ``MarkingService.mark_rest``."""
        return self.marking.mark_rest(
            sheet_key(self.ctx, source, time),
            status,
            t,
            twice=twice,
            check=self._check(source, time, day),
        )

    def write_note(self, source: str, time: str, note: str, day: date | None) -> None:
        self.marking.write_note(
            sheet_key(self.ctx, source, time), note, check=self._check(source, time, day)
        )

    def _check(self, source: str, time: str, day: date | None) -> Callable[[], None]:
        """What must be true, under the lock, for a mark of this page: it is still the day
        the page was opened on, and the training is on today's schedule and takes place."""

        def check() -> None:
            if day is not None and day != self.ctx.today():  # left open overnight
                raise ValidationFailed({"day": "today.error.day"})
            training, _roster = self._training(source, time)
            if training.closed is not None:  # cancelled or moved while the page was open
                raise ValidationFailed({"source": closed_key(training.closed)})

        return check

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

        self.marking.write(
            sheet_key(self.ctx, source, time),
            scanned,
            check=self._check(source, time, day),
            mark_source=MARK_SOURCE_QR,
        )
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
