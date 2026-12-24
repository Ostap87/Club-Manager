"""Attendance rules: coach scope, roster, saving marks (direct or proposed), statistics."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, time
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Date,
    Select,
    String,
    false,
    func,
    literal,
    or_,
    select,
    union_all,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, lazyload

from app.core.audit.service import record
from app.core.changes.service import ChangeRequestService
from app.core.context import ClubContext
from app.core.db import savepoint
from app.core.errors import ValidationFailed
from app.core.events.bus import bus
from app.core.models import ChangeRequest, User
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.admin_rights import visible_users
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.tenancy import NotFound, TenantRepository
from app.core.ui import module_hidden
from app.modules.athletes.extensions import TrainingVisit
from app.modules.athletes.models import Athlete, AthleteStatus, Discipline, MemberClub
from app.modules.athletes.models import athlete_discipline as ad
from app.modules.athletes.models import member_club_coach as mcc
from app.modules.athletes.queries import live_clubs, scoped
from app.modules.athletes.service import DisciplineService, MemberClubService
from app.modules.attendance.events import AttendanceRecorded
from app.modules.attendance.extensions import (
    ROSTER_SOURCE,
    Closed,
    Roster,
    RosterSource,
    SourceName,
    Training,
)
from app.modules.attendance.models import AttendanceMark, AttendanceSession, MarkStatus

ATTENDANCE = "attendance"
ENTITY = "attendance_session"
STATUSES = tuple(s.value for s in MarkStatus)
# No training is recorded for a day before this one. A day far in the past is a slip of
# the finger (the year 0026), and arithmetic on the first days there are overflows.
MIN_DAY = date(2000, 1, 1)
EARLY = "attendance.error.early"
# Two requests wrote the sheet of one training at the same moment: the second one is told.
SAME_TRAINING = "attendance.error.same_training"


def marks_lock(member_club_id: str) -> Select[tuple[str]]:
    """The statement that puts whoever writes marks at a member club in a queue. On
    PostgreSQL it locks the row of the member club ``FOR NO KEY UPDATE``: the writers of
    marks wait for each other, and nothing else does (a plain ``FOR UPDATE`` would also
    hold up every insert of a row that refers to the member club: a new athlete, a new
    group). SQLite has no row locks and leaves the clause out: there ``savepoint`` holds
    the write lock of the whole database."""
    return (
        select(MemberClub.id).where(MemberClub.id == member_club_id).with_for_update(key_share=True)
    )


def lock_marks(session: Session, member_club_id: str) -> None:
    """Wait for the others who write marks at this member club, inside ``savepoint``
    and before anything the decision depends on is read: the coach's tap, a sheet sent as
    a whole, an approved proposal, a scan, and the cancelling of a training. They all
    take this one lock and no other, or two of them would wait for each other."""
    session.scalar(marks_lock(member_club_id))


def too_early(day: date) -> bool:
    return day < MIN_DAY


def club_scope(ctx: ClubContext) -> ColumnElement[bool] | None:
    """Sessions follow the coach scope of athletes: only member clubs the coach is
    assigned to; a coach without clubs sees no sessions; admins are not limited."""
    if ctx.actor.is_admin:
        return None
    if not ctx.actor.user_id:
        return false()
    assigned = select(mcc.c.member_club_id).where(
        mcc.c.user_id == ctx.actor.user_id, mcc.c.member_club_id.in_(live_clubs())
    )
    return AttendanceSession.member_club_id.in_(assigned)


def took_place() -> ColumnElement[bool]:
    """The record says something: it has a mark or a note. When every mark is taken back
    the record stays (a scan of the entrance is remembered by it), but the training is not
    marked: it may be cancelled or moved, and no figure counts it."""
    return or_(AttendanceSession.marks.any(), func.coalesce(AttendanceSession.note, "") != "")


def same_training(s: AttendanceSession) -> list[ColumnElement[bool]]:
    """The other live sheets of the training ``s`` is the sheet of."""
    same = [
        AttendanceSession.club_id == s.club_id,
        AttendanceSession.deleted_at.is_(None),
        AttendanceSession.id != s.id,
        AttendanceSession.member_club_id == s.member_club_id,
        AttendanceSession.held_on == s.held_on,
        AttendanceSession.start_time.is_(None)
        if s.start_time is None
        else AttendanceSession.start_time == s.start_time,
    ]
    if s.source:
        same.append(AttendanceSession.source == s.source)
    else:
        same.append(AttendanceSession.source.is_(None))
        same.append(
            AttendanceSession.discipline_id.is_(None)
            if not s.discipline_id
            else AttendanceSession.discipline_id == s.discipline_id
        )
    return same


def settle_twins(session: Session, s: AttendanceSession) -> None:
    """After a sheet of a group's training was deleted or restored: when every live
    sheet of that training is one the unique index leaves out (``twin``: there were two
    when the index came), the one that says most is the sheet of the training again and
    the index guards it."""
    if not s.source:
        return
    live = list(session.scalars(select(AttendanceSession).where(*same_training(s))))
    if s.deleted_at is None:
        live.append(s)
    if live and all(x.twin for x in live):
        min(live, key=lambda x: (not (x.marks or x.note), x.id)).twin = False
        session.flush()


def restore_session(session: Session, ctx: ClubContext, s: AttendanceSession) -> None:
    """Restore a deleted training (administrators only). Refused when the same training
    was marked again after the delete: two sheets of one training would count every
    athlete twice. A sheet of the same training that says nothing (every mark taken
    back, no note) goes to the trash instead: one training has one live sheet."""
    same = same_training(s)
    if session.scalar(select(AttendanceSession.id).where(*same, took_place()).limit(1)):
        raise ValidationFailed({"_": "attendance.error.restore_twin"})
    closed = training_closed(session, ctx, s.source, s.held_on, s.start_time)
    if closed is not None:
        # The training was cancelled or moved after its sheet was deleted: the marks
        # would come back and use up trainings of the memberships.
        raise ValidationFailed({"_": closed_key(closed)})
    repo = SessionRepository(session, ctx)
    try:
        with savepoint(session):
            if s.source:
                for empty in session.scalars(select(AttendanceSession).where(*same)):
                    repo.soft_delete(empty)
                session.flush()
            repo.restore(s)
            session.flush()
            settle_twins(session, s)
    except IntegrityError:  # marked again at this very moment
        raise ValidationFailed({"_": "attendance.error.restore_twin"}) from None


def training_closed(
    session: Session, ctx: ClubContext, source: str | None, day: date, start: time | None
) -> Closed | None:
    """Why the training of ``<key>:<value>`` planned for ``day`` at ``start`` cannot be
    marked (it is cancelled or was moved); None when it can, and when the module that
    knows the schedule is off for the club. It does not depend on the viewer."""
    key, _, value = (source or "").partition(":")
    if not key or not value:
        return None
    access = ModuleAccess(session, ctx.club_id)
    for module, item in registry.extensions(ROSTER_SOURCE):
        if (
            isinstance(item, RosterSource)
            and item.key == key
            and item.closed is not None
            and access.is_enabled(module)
        ):
            return item.closed(session, ctx, value, day, start.strftime("%H:%M") if start else "")
    return None


def closed_key(closed: Closed) -> str:
    """The words of a refusal to mark a training that does not take place."""
    return "attendance.error.training_moved" if closed.moved else "attendance.error.cancelled"


def present_since(club_id: str, since: date) -> Any:
    """(athlete_id, visits, last visit) of present marks on or after ``since``."""
    return (
        select(
            AttendanceMark.athlete_id,
            func.count(AttendanceMark.id),
            func.max(AttendanceSession.held_on),
        )
        .join(AttendanceSession, AttendanceSession.id == AttendanceMark.session_id)
        .where(
            AttendanceSession.club_id == club_id,
            AttendanceSession.deleted_at.is_(None),
            AttendanceSession.held_on >= since,
            AttendanceMark.status == MarkStatus.PRESENT.value,
        )
        .group_by(AttendanceMark.athlete_id)
    )


def attended_since(club_id: str, since: date) -> Select[Any]:
    """Ids of athletes with at least one present mark on or after ``since``."""
    return (
        select(AttendanceMark.athlete_id)
        .join(AttendanceSession, AttendanceSession.id == AttendanceMark.session_id)
        .where(
            AttendanceSession.club_id == club_id,
            AttendanceSession.deleted_at.is_(None),
            AttendanceSession.held_on >= since,
            AttendanceMark.status == MarkStatus.PRESENT.value,
        )
    )


def trainings_since(
    session: Session, ctx: ClubContext, since: Mapping[str, date]
) -> dict[str, int]:
    """Trainings each athlete attended after their own date (``athlete.training_count``).
    Counted in the database: the dates travel as a small table joined to the marks."""
    out = dict.fromkeys(since, 0)
    ids = list(since)
    for i in range(0, len(ids), 200):
        pairs = [
            select(
                literal(athlete_id, String(26)).label("athlete_id"),
                literal(since[athlete_id], Date).label("since"),
            )
            for athlete_id in ids[i : i + 200]
        ]
        dates = (union_all(*pairs) if len(pairs) > 1 else pairs[0]).subquery("dates")
        rows = session.execute(
            select(AttendanceMark.athlete_id, func.count(AttendanceMark.id))
            .join(AttendanceSession, AttendanceSession.id == AttendanceMark.session_id)
            .join(dates, dates.c.athlete_id == AttendanceMark.athlete_id)
            .where(
                AttendanceSession.club_id == ctx.club_id,
                AttendanceSession.deleted_at.is_(None),
                AttendanceSession.held_on > dates.c.since,
                AttendanceMark.status == MarkStatus.PRESENT.value,
            )
            .group_by(AttendanceMark.athlete_id)
        )
        out.update({athlete_id: int(n) for athlete_id, n in rows})
    return out


def present_visits(
    session: Session, club_id: str, athlete_ids: Sequence[str], first: date, last: date
) -> list[TrainingVisit]:
    """The trainings the athletes were marked present at from ``first`` to ``last``
    (``athlete.training_visits``), oldest first; deleted trainings are not counted. It is
    asked for another module's arithmetic and takes no viewer."""
    found: list[tuple[tuple[date, str, str], TrainingVisit]] = []
    ids = list(athlete_ids)
    for i in range(0, len(ids), 500):
        rows = session.execute(
            select(
                AttendanceMark.athlete_id,
                AttendanceSession.held_on,
                AttendanceSession.id,
                AttendanceSession.member_club_id,
                AttendanceSession.start_time,
                MemberClub.short_name,
                MemberClub.name,
                Discipline.name,
            )
            .join(AttendanceSession, AttendanceSession.id == AttendanceMark.session_id)
            .outerjoin(MemberClub, MemberClub.id == AttendanceSession.member_club_id)
            .outerjoin(Discipline, Discipline.id == AttendanceSession.discipline_id)
            .where(
                AttendanceSession.club_id == club_id,
                AttendanceSession.deleted_at.is_(None),
                AttendanceSession.held_on >= first,
                AttendanceSession.held_on <= last,
                AttendanceMark.athlete_id.in_(ids[i : i + 500]),
                AttendanceMark.status == MarkStatus.PRESENT.value,
            )
        )
        for athlete_id, held_on, sid, member_club_id, start, short, name, discipline in rows:
            hour = start.strftime("%H:%M") if start else ""
            visit = TrainingVisit(
                athlete_id=athlete_id,
                on=held_on,
                training_id=sid,
                member_club_id=member_club_id,
                label=" · ".join(p for p in (short or name, discipline, hour) if p),
                href=f"/attendance/sessions/{sid}",
            )
            found.append(((held_on, hour, sid), visit))
    # A stable order: of two trainings of one day the later one is the one over a limit.
    found.sort(key=lambda pair: pair[0])
    return [visit for _key, visit in found]


class SessionRepository(TenantRepository[AttendanceSession]):
    model = AttendanceSession

    def query(self, *, include_deleted: bool | None = None) -> Select[tuple[AttendanceSession]]:
        stmt = super().query(include_deleted=include_deleted)
        cond = club_scope(self.ctx)
        return stmt if cond is None else stmt.where(cond)


@dataclass
class SessionFilter:
    member_club_id: str = ""
    discipline_id: str = ""
    date_from: date | None = None
    date_to: date | None = None
    deleted: bool = False
    # The filters of the journal page only.
    disciplines: Sequence[str] = ()  # any of them
    coaches: Sequence[str] = ()
    source: str = ""  # "group:<id>"
    mine: Sequence[str] | None = None  # the viewer's own sources; also what they recorded
    athletes: Select[tuple[str]] | None = None  # trainings with a mark of one of them

    @classmethod
    def from_params(cls, params: Mapping[str, str]) -> SessionFilter:
        return cls(
            member_club_id=(params.get("club") or "").strip()[:26],
            discipline_id=(params.get("discipline") or "").strip()[:26],
            date_from=parse_date(params.get("from")),
            date_to=parse_date(params.get("to")),
            deleted=params.get("deleted") == "1",
        )


class SessionRows(Sequence[AttendanceSession]):
    """The sessions of a statement for ``paginate``: the database counts them and gives the
    rows of one page only, without their marks."""

    def __init__(self, session: Session, stmt: Select[tuple[AttendanceSession]]) -> None:
        self._session = session
        self._stmt = stmt.options(lazyload(AttendanceSession.marks))
        ids = stmt.with_only_columns(AttendanceSession.id).order_by(None).subquery()
        self._total = int(session.scalar(select(func.count()).select_from(ids)) or 0)

    def __len__(self) -> int:
        return self._total

    def __getitem__(self, index: Any) -> Any:
        if not isinstance(index, slice):
            return self[index : index + 1][0]
        start, stop, _step = index.indices(self._total)
        stmt = self._stmt.offset(start).limit(max(stop - start, 0))
        return list(self._session.scalars(stmt))

    def __iter__(self) -> Iterator[AttendanceSession]:
        return iter(self[:])


@dataclass
class SaveResult:
    session: AttendanceSession | None = None
    change: ChangeRequest | None = None
    created: bool = False


@dataclass
class MonthBar:
    label: str
    present: int
    total: int


@dataclass
class AthleteStats:
    present: int
    total: int  # present + absent (excused sessions are not counted against the athlete)
    excused: int
    last_visit: date | None
    months: list[MonthBar] = field(default_factory=list)

    @property
    def pct(self) -> int | None:
        return round(100 * self.present / self.total) if self.total else None


def parse_date(raw: Any) -> date | None:
    try:
        return date.fromisoformat(str(raw).strip()) if raw else None
    except ValueError:
        return None


def parse_time(raw: Any) -> time | None:
    try:
        return time.fromisoformat(str(raw).strip()) if raw else None
    except ValueError:
        return None


def months_back(today: date, n: int) -> date:
    """First day of the month ``n`` months before ``today``'s month."""
    y, m = today.year, today.month - n
    while m < 1:
        y, m = y - 1, m + 12
    return date(y, m, 1)


class AttendanceService:
    def __init__(self, session: Session, ctx: ClubContext, perms: PermissionService) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.repo = SessionRepository(session, ctx)

    # ---- reference data -----------------------------------------------------------------

    def clubs(self) -> Sequence[MemberClub]:
        return MemberClubService(self.session, self.ctx).visible()

    def disciplines(self) -> Sequence[Discipline]:
        return DisciplineService(self.session, self.ctx).list(active_only=True)

    # ---- queries ------------------------------------------------------------------------

    def _matching(self, f: SessionFilter) -> Select[tuple[AttendanceSession]]:
        """The sessions of the filter, the latest first."""
        stmt = self.repo.query(include_deleted=f.deleted)
        if f.deleted:
            stmt = stmt.where(AttendanceSession.deleted_at.is_not(None))
        if f.member_club_id:
            stmt = stmt.where(AttendanceSession.member_club_id == f.member_club_id)
        if f.discipline_id:
            stmt = stmt.where(AttendanceSession.discipline_id == f.discipline_id)
        if f.date_from:
            stmt = stmt.where(AttendanceSession.held_on >= f.date_from)
        if f.date_to:
            stmt = stmt.where(AttendanceSession.held_on <= f.date_to)
        if f.disciplines:
            stmt = stmt.where(AttendanceSession.discipline_id.in_(f.disciplines))
        if f.coaches:
            stmt = stmt.where(AttendanceSession.coach_user_id.in_(f.coaches))
        if f.source:
            stmt = stmt.where(AttendanceSession.source == f.source)
        if f.mine is not None:
            stmt = stmt.where(
                or_(
                    AttendanceSession.coach_user_id == self.ctx.actor.user_id,
                    AttendanceSession.source.in_(f.mine),
                )
            )
        if f.athletes is not None:
            marked = select(AttendanceMark.session_id).where(
                AttendanceMark.club_id == self.ctx.club_id,
                AttendanceMark.athlete_id.in_(f.athletes),
            )
            stmt = stmt.where(AttendanceSession.id.in_(marked))
        return stmt.order_by(
            AttendanceSession.held_on.desc(),
            AttendanceSession.start_time.desc().nulls_last(),
            AttendanceSession.id,  # the same order on every page of the journal
        )

    def sessions(self, f: SessionFilter) -> Sequence[AttendanceSession]:
        return self.repo.list(self._matching(f).limit(500))

    def journal(self, f: SessionFilter) -> SessionRows:
        """All of them, read page by page."""
        return SessionRows(self.session, self._matching(f))

    def journal_choices(self) -> tuple[list[User], dict[str, SourceName]]:
        """Who recorded the sessions the viewer sees, and the groups they are of
        (``source_names``): what the journal can be filtered by."""
        seen = self.repo.query()
        coaches = select(User).where(
            User.id.in_(seen.with_only_columns(AttendanceSession.coach_user_id)),
            User.deleted_at.is_(None),
            visible_users(self.ctx.actor),
        )
        used = set(
            self.session.scalars(seen.with_only_columns(AttendanceSession.source).distinct())
        )
        names = {k: v for k, v in self.source_names().items() if k in used}
        return list(self.session.scalars(coaches.order_by(User.display_name))), names

    def source_names(self) -> dict[str, SourceName]:
        """The names of the roster sources' values the viewer may see: "group:<id>" -> the
        training group."""
        actor = self.ctx.actor
        access = ModuleAccess(self.session, self.ctx.club_id)
        return {
            f"{item.key}:{found.value}": found
            for module, item in registry.extensions(ROSTER_SOURCE)
            if isinstance(item, RosterSource)
            and item.names is not None
            and access.is_enabled(module, actor.role)
            and not module_hidden(self.session, actor, module)
            and (not item.resource or self.perms.can_read(item.resource))
            for found in item.names(self.session, self.ctx)
        }

    def get(self, session_id: str, *, include_deleted: bool = False) -> AttendanceSession:
        return self.repo.get(session_id, include_deleted=include_deleted)

    def find(
        self,
        member_club_id: str,
        held_on: date,
        discipline_id: str | None,
        start_time: time | None = None,
        source: str | None = None,
    ) -> AttendanceSession | None:
        """The session of this training. A group's training (``source``) is its own
        session, so two groups at the same hour do not share one sheet; it is found by
        the group, its club, the date and the hour, whatever discipline the group has
        now. An empty record may stand beside a restored one: the one with marks counts."""
        stmt = self.repo.query().where(
            AttendanceSession.held_on == held_on,
            AttendanceSession.start_time.is_(None)
            if start_time is None
            else AttendanceSession.start_time == start_time,
        )
        if source:
            stmt = stmt.where(
                AttendanceSession.source == source,
                AttendanceSession.member_club_id == member_club_id,
            )
        else:
            stmt = stmt.where(
                AttendanceSession.source.is_(None),
                AttendanceSession.member_club_id == member_club_id,
                AttendanceSession.discipline_id.is_(None)
                if not discipline_id
                else AttendanceSession.discipline_id == discipline_id,
            )
        found: AttendanceSession | None = self.session.scalars(
            stmt.order_by(took_place().desc(), AttendanceSession.id).limit(1)
        ).first()  # type: ignore[assignment]
        return found

    def source_roster(self, source: str | None, day: date | None = None) -> Roster | None:
        """The roster of ``<key>:<value>`` on ``day`` (default: today) from a module that
        is enabled and not hidden from the viewer, when the viewer may use it (a
        training group of their member clubs)."""
        key, _, value = (source or "").partition(":")
        if not key or not value or len(source or "") > 64:
            return None
        actor = self.ctx.actor
        access = ModuleAccess(self.session, self.ctx.club_id)
        for module, item in registry.extensions(ROSTER_SOURCE):
            if (
                isinstance(item, RosterSource)
                and item.key == key
                and access.is_enabled(module, actor.role)
                and not module_hidden(self.session, actor, module)
            ):
                roster = item.resolve(self.session, self.ctx, value, day or self.ctx.today())
                if roster is not None and roster.member_club_id in {c.id for c in self.clubs()}:
                    return roster
        return None

    def has_schedule(self) -> bool:
        """May the viewer read any schedule of trainings (a module that names them is on,
        not hidden, and its right is given)? Without one ``trainings`` is always empty."""
        access = ModuleAccess(self.session, self.ctx.club_id)
        return any(
            isinstance(item, RosterSource)
            and item.trainings is not None
            and access.is_enabled(module, self.ctx.actor.role)
            and not module_hidden(self.session, self.ctx.actor, module)
            and (not item.resource or self.perms.can_read(item.resource))
            for module, item in registry.extensions(ROSTER_SOURCE)
        )

    def trainings(self, day: date, *, every: bool = False) -> list[Training]:
        """The trainings of ``day`` the roster sources know of (the schedule of the
        training groups), for the viewer: shortcuts into the marking sheet. ``every``:
        also those that have no sheet to open yet (a reader's unmarked training)."""
        actor = self.ctx.actor
        access = ModuleAccess(self.session, self.ctx.club_id)
        found: list[Training] = []
        for module, item in registry.extensions(ROSTER_SOURCE):
            if (
                isinstance(item, RosterSource)
                and item.trainings is not None
                and access.is_enabled(module, actor.role)
                and not module_hidden(self.session, actor, module)
            ):
                found += item.trainings(self.session, self.ctx, day)
        if any(t.present == 0 for t in found):
            # Every mark taken back: the record is there, the training is not marked.
            empty = {
                (s.source, s.start_time)
                for s in self.session.scalars(
                    select(AttendanceSession).where(
                        AttendanceSession.club_id == self.ctx.club_id,
                        AttendanceSession.held_on == day,
                        AttendanceSession.deleted_at.is_(None),
                        ~AttendanceSession.marks.any(),
                    )
                )
            }
            found = [
                replace(t, present=None) if (t.source, parse_time(t.time)) in empty else t
                for t in found
            ]
        if not every:
            found = [t for t in found if t.href]
        return sorted(found, key=lambda t: (not t.own, t.time, t.label))

    @staticmethod
    def only_of(source: str | None, listed: Roster | None) -> Sequence[str] | None:
        """Who the sheet is limited to. A session of a group whose list cannot be read
        now (the module is off, the viewer has no access to groups) keeps to the people
        already marked: it must not grow to the whole club."""
        if listed is not None:
            return listed.athlete_ids
        return [] if source else None

    def roster(
        self,
        member_club_id: str,
        discipline_id: str | None,
        existing: AttendanceSession | None,
        only: Sequence[str] | None = None,
    ) -> list[Athlete]:
        """Active athletes of the club (training the discipline) plus anyone already
        marked in the session, in the coach scope. ``only``: the sheet is for these
        athletes (a training group), whatever disciplines they are tagged with."""
        stmt = select(Athlete).where(
            Athlete.club_id == self.ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.status == AthleteStatus.ACTIVE.value,
            Athlete.member_club_id == member_club_id,
        )
        if only is not None:
            stmt = stmt.where(Athlete.id.in_(list(only)))
        elif discipline_id:
            stmt = stmt.where(
                Athlete.id.in_(select(ad.c.athlete_id).where(ad.c.discipline_id == discipline_id))
            )
        athletes = {a.id: a for a in self.session.scalars(scoped(stmt, self.ctx))}
        if existing is not None and existing.marks:
            ids = [m.athlete_id for m in existing.marks if m.athlete_id not in athletes]
            if ids:
                extra = select(Athlete).where(
                    Athlete.club_id == self.ctx.club_id,
                    Athlete.deleted_at.is_(None),
                    Athlete.id.in_(ids),
                )
                athletes.update({a.id: a for a in self.session.scalars(scoped(extra, self.ctx))})
        return sorted(athletes.values(), key=lambda a: a.sort_name)

    # ---- validation ---------------------------------------------------------------------

    def clean(
        self, raw: Mapping[str, Any], existing: AttendanceSession | None, today: date
    ) -> dict[str, Any]:
        """Validate a JSON-safe payload. Returns the normalised payload."""
        errors: dict[str, str] = {}
        held_on: date | None
        if existing is not None:
            # A recorded sheet says whose it is and of which day: what the request names
            # cannot move it to another member club, nor make a past day today's (the
            # marks of a past day may need an approval).
            club_id, held_on = existing.member_club_id, existing.held_on
        else:
            club_id = str(raw.get("member_club_id") or "")
            held_on = parse_date(raw.get("held_on"))
            if held_on is None:
                errors["held_on"] = "attendance.error.date"
            elif too_early(held_on):
                raise ValidationFailed({"held_on": EARLY})
            elif held_on > today:
                errors["held_on"] = "attendance.error.future"
        source: str | None
        if existing is not None:
            discipline_id = existing.discipline_id
            start = existing.start_time
            source = existing.source
            listed = self.source_roster(source, existing.held_on)
        else:
            discipline_id = str(raw.get("discipline_id") or "") or None
            start = parse_time(raw.get("start_time"))
            if raw.get("start_time") and start is None:
                errors["start_time"] = "attendance.error.time"
            source = str(raw.get("source") or "") or None
            listed = self.source_roster(source, held_on)
            if source and listed is None:
                errors["source"] = "attendance.error.source"
            elif listed is not None:  # the group decides the club and the discipline
                club_id, discipline_id = listed.member_club_id, listed.discipline_id
        if club_id not in {c.id for c in self.clubs()}:
            errors["member_club_id"] = "attendance.error.club"
        if (
            existing is None
            and listed is None  # a group keeps its discipline even when it is switched off
            and discipline_id
            and discipline_id not in {d.id for d in self.disciplines()}
        ):
            errors["discipline_id"] = "attendance.error.discipline"
        if held_on is not None and not errors:
            closed = training_closed(
                self.session,
                self.ctx,
                source,
                existing.held_on if existing is not None else held_on,
                start,
            )
            if closed is not None:
                errors["source"] = closed_key(closed)
        if existing is not None and "note" not in raw:
            note = existing.note
        else:
            note = " ".join(str(raw.get("note") or "").split())[:500] or None
        marks_raw = raw.get("marks") or {}
        if not isinstance(marks_raw, Mapping):
            errors["marks"] = "attendance.error.marks"
            marks_raw = {}
        if errors:
            raise ValidationFailed(errors)
        only = self.only_of(source, listed)
        allowed = {a.id for a in self.roster(club_id, discipline_id, existing, only)}
        marks: dict[str, str] = {}
        for aid, status in marks_raw.items():
            if str(status) not in STATUSES:
                raise ValidationFailed({"marks": "attendance.error.status"})
            if str(aid) not in allowed:
                raise ValidationFailed({"marks": "attendance.error.athlete"})
            marks[str(aid)] = str(status)
        assert held_on is not None
        return {
            "member_club_id": club_id,
            "held_on": held_on.isoformat(),
            "discipline_id": discipline_id,
            "start_time": start.strftime("%H:%M") if start else None,
            "source": source,
            "note": note,
            "marks": marks,
        }

    # ---- writing ------------------------------------------------------------------------

    def decision(self, existing: AttendanceSession | None) -> Decision:
        return self.perms.decision(f"{ATTENDANCE}.{'update' if existing else 'create'}")

    def save(
        self,
        raw: Mapping[str, Any],
        existing: AttendanceSession | None = None,
        *,
        today: date,
        mark_source: str | None = None,
        locked: bool = False,
    ) -> SaveResult:
        """Write level: applied directly. Propose level: today's session is applied
        directly (routine marking); anything dated in the past becomes a change request
        for the admin. Read or none: denied.

        Two requests must not each find "no sheet of this training yet" and each start
        one (the training would be counted twice), so the sheet is looked for under the
        lock of the marks, and a sheet given by the caller is read again under it.
        ``locked``: the caller holds that lock already and read ``existing`` under it
        (``MarkingService.write``). Should a second sheet be written all the same, the
        unique index of the database refuses it, and the person is told."""
        if self.decision(existing) == Decision.DENY:  # before any lock is asked for
            raise PermissionDenied(f"{ATTENDANCE}.{'update' if existing else 'create'}")
        try:
            with savepoint(self.session):
                return self._save(raw, existing, today, mark_source, locked)
        except IntegrityError:
            raise ValidationFailed({"_": SAME_TRAINING}) from None

    def _save(
        self,
        raw: Mapping[str, Any],
        existing: AttendanceSession | None,
        today: date,
        mark_source: str | None,
        locked: bool,
    ) -> SaveResult:
        decision = self.decision(existing)
        if existing is not None and not locked:
            lock_marks(self.session, existing.member_club_id)
            self.reread(existing)
        if existing is None:
            # Marking the same club/date/discipline/time again re-opens that session.
            probe = self.clean({**raw, "marks": {}}, None, today)
            if not locked:
                lock_marks(self.session, probe["member_club_id"])
            existing = self.find(
                probe["member_club_id"],
                date.fromisoformat(probe["held_on"]),
                probe["discipline_id"],
                parse_time(probe["start_time"]),
                probe["source"],
            )
            if existing is not None:
                decision = self.decision(existing)
                if decision == Decision.DENY:
                    raise PermissionDenied(f"{ATTENDANCE}.update")
        data = self.clean(raw, existing, today)
        past = date.fromisoformat(data["held_on"]) < today
        if decision == Decision.PROPOSE and past:
            before = snapshot(existing)
            if not (_changed(data, before) if existing else data["marks"] or data.get("note")):
                raise ValidationFailed({"marks": "attendance.error.nothing_to_send"})
            cr = ChangeRequestService(self.session, self.ctx).propose(
                ENTITY,
                "update" if existing else "create",
                _changed(data, before) if existing else data,
                before=before,
                entity_id=existing.id if existing else None,
                summary=data["held_on"],
            )
            return SaveResult(session=existing, change=cr)
        created = existing is None
        saved = self.apply(data, existing, mark_source=mark_source)
        return SaveResult(session=saved, created=created)

    def reread(self, s: AttendanceSession) -> None:
        """Forget what was read of the sheet before the lock was taken: somebody may
        have marked or deleted it while this request waited."""
        for mark in list(s.marks):
            self.session.expire(mark)
        self.session.expire(s)
        if s.deleted_at is not None:
            raise NotFound(f"AttendanceSession {s.id}")

    def apply(
        self,
        data: Mapping[str, Any],
        existing: AttendanceSession | None,
        *,
        mark_source: str | None = None,
        led: bool = True,
    ) -> AttendanceSession:
        """Write an already validated payload (also used when a proposal is approved).
        ``mark_source`` is kept on every mark this call writes or changes: None for the
        coach's sheet, "qr" for a scan. A mark that stays as it was keeps its own.
        ``led``: a new sheet names whoever writes it as the coach; not so for a scan at
        the entrance."""
        s = existing
        if s is None:
            s = AttendanceSession(
                member_club_id=data["member_club_id"],
                held_on=date.fromisoformat(data["held_on"]),
                discipline_id=data.get("discipline_id"),
                start_time=parse_time(data.get("start_time")),
                coach_user_id=self.ctx.actor.user_id if led else None,
                note=data.get("note"),
                source=data.get("source"),
            )
            self.repo.add(s)
            self.session.flush()
        elif "note" in data and data["note"] != s.note:
            s.note = data["note"]
        current = {m.athlete_id: m for m in s.marks}
        changes: dict[str, list[Any]] = {}
        if existing is None and s.start_time is not None:
            changes["start_time"] = [None, s.start_time.strftime("%H:%M")]
        for aid, status in dict(data.get("marks") or {}).items():
            mark = current.get(aid)
            if mark is None:
                s.marks.append(
                    AttendanceMark(
                        club_id=self.ctx.club_id, athlete_id=aid, status=status, source=mark_source
                    )
                )
                changes[f"marks.{aid}"] = [None, status]
            elif mark.status != status:
                changes[f"marks.{aid}"] = [mark.status, status]
                mark.status = status
                mark.source = mark_source
        self.session.flush()
        if changes:
            record(self.session, "update", ENTITY, s.id, changes=changes)
        self._recorded(s)
        return s

    def _recorded(self, s: AttendanceSession) -> None:
        present = tuple(sorted(m.athlete_id for m in s.marks if m.status == MarkStatus.PRESENT))
        bus.publish(
            self.session,
            AttendanceRecorded(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                session_id=s.id,
                member_club_id=s.member_club_id,
                date=s.held_on,
                present_ids=present,
            ),
        )

    def unmark(self, s: AttendanceSession, athlete_id: str) -> None:
        """Take one mark back: the athlete is "not marked" again (a slip of the finger).
        The change log keeps what it was."""
        if self.decision(s) == Decision.DENY:
            raise PermissionDenied(f"{ATTENDANCE}.update")
        mark = next((m for m in s.marks if m.athlete_id == athlete_id), None)
        if mark is None:
            return
        changes = {f"marks.{athlete_id}": [mark.status, None]}
        s.marks.remove(mark)
        self.session.flush()
        record(self.session, "update", ENTITY, s.id, changes=changes)
        self._recorded(s)

    def delete(self, s: AttendanceSession) -> None:
        self.repo.soft_delete(s)
        self.session.flush()
        settle_twins(self.session, s)

    def restore(self, s: AttendanceSession) -> None:
        restore_session(self.session, self.ctx, s)

    # ---- statistics ---------------------------------------------------------------------

    def athlete_stats(self, athlete_id: str, today: date, months: int = 3) -> AthleteStats:
        since = months_back(today, months - 1)
        rows = self.session.execute(
            select(AttendanceSession.held_on, AttendanceMark.status)
            .join(AttendanceMark, AttendanceMark.session_id == AttendanceSession.id)
            .where(
                AttendanceSession.club_id == self.ctx.club_id,
                AttendanceSession.deleted_at.is_(None),
                AttendanceSession.held_on >= since,
                AttendanceSession.held_on <= today,
                AttendanceMark.athlete_id == athlete_id,
            )
        ).all()
        bars = {
            (d.year, d.month): MonthBar(d.strftime("%m.%Y"), 0, 0)
            for d in (months_back(today, k) for k in range(months - 1, -1, -1))
        }
        present = total = excused = 0
        for held_on, status in rows:
            bar = bars.get((held_on.year, held_on.month))
            if status == MarkStatus.EXCUSED:
                excused += 1
                continue
            total += 1
            if bar:
                bar.total += 1
            if status == MarkStatus.PRESENT:
                present += 1
                if bar:
                    bar.present += 1
        last = self.session.scalar(
            select(func.max(AttendanceSession.held_on))
            .join(AttendanceMark, AttendanceMark.session_id == AttendanceSession.id)
            .where(
                AttendanceSession.club_id == self.ctx.club_id,
                AttendanceSession.deleted_at.is_(None),
                AttendanceMark.athlete_id == athlete_id,
                AttendanceMark.status == MarkStatus.PRESENT.value,
            )
        )
        return AthleteStats(present, total, excused, last, list(bars.values()))

    def recent_sessions(self, athlete_id: str, limit: int = 8) -> list[tuple[date, str]]:
        rows = self.session.execute(
            select(AttendanceSession.held_on, AttendanceMark.status)
            .join(AttendanceMark, AttendanceMark.session_id == AttendanceSession.id)
            .where(
                AttendanceSession.club_id == self.ctx.club_id,
                AttendanceSession.deleted_at.is_(None),
                AttendanceMark.athlete_id == athlete_id,
            )
            .order_by(AttendanceSession.held_on.desc())
            .limit(limit)
        ).all()
        return [(d, s) for d, s in rows]


def snapshot(s: AttendanceSession | None) -> dict[str, Any]:
    if s is None:
        return {}
    return {
        "member_club_id": s.member_club_id,
        "held_on": s.held_on.isoformat(),
        "discipline_id": s.discipline_id,
        "start_time": s.start_time.strftime("%H:%M") if s.start_time else None,
        "source": s.source,
        "note": s.note,
        "marks": {m.athlete_id: m.status for m in s.marks},
    }


def _changed(data: Mapping[str, Any], before: Mapping[str, Any]) -> dict[str, Any]:
    """Only the fields (and marks) an update actually changes."""
    out: dict[str, Any] = {}
    if data.get("note") != before.get("note"):
        out["note"] = data.get("note")
    old_marks = dict(before.get("marks") or {})
    marks = {a: s for a, s in dict(data.get("marks") or {}).items() if old_marks.get(a) != s}
    if marks:
        out["marks"] = marks
    return out


def counts_by_session(session: Session, ids: Iterable[str]) -> dict[str, dict[str, int]]:
    ids = list(ids)
    out: dict[str, dict[str, int]] = {i: {s: 0 for s in STATUSES} for i in ids}
    for i in range(0, len(ids), 500):
        rows = session.execute(
            select(AttendanceMark.session_id, AttendanceMark.status, func.count())
            .where(AttendanceMark.session_id.in_(ids[i : i + 500]))
            .group_by(AttendanceMark.session_id, AttendanceMark.status)
        )
        for sid, status, n in rows:
            out[sid][status] = int(n)
    return out
