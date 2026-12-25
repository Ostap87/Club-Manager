"""Absence notices: which trainings are ahead, saying "I will not come", taking it back,
and who of the staff may read it.

The cabinet's side checks that the account owns the athlete (the portal) and reads by club
and athlete. The staff's side is bound to the group's marking sheet: whoever may not open
the sheet of a group sees no notice about its trainings, because a reason may be an
illness.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import club_local_now
from app.core.context import Actor, ClubContext
from app.core.db import lately, savepoint
from app.core.errors import ValidationFailed
from app.core.events.bus import bus
from app.core.i18n import get_translator
from app.core.models import STAFF_ROLES, User, UserClub
from app.core.modules.registry import ModuleAccess
from app.core.rbac.service import PermissionDenied
from app.core.tenancy import NotFound, TenantRepository
from app.modules.absence.events import AbsenceReported, AbsenceWithdrawn
from app.modules.absence.models import Absence
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.queries import scoped
from app.modules.groups import sessions
from app.modules.groups.models import TrainingGroup, TrainingGroupMember, TrainingSessionChange
from app.modules.groups.service import GROUP, GroupService, group_service
from app.modules.groups.sessions import Occurrence
from app.modules.portal.minors import MinorMarks, sent_by_minor

MODULE = "absence"
REASONS = ("illness", "study", "family", "personal", "other")
AHEAD_DAYS = 14  # the trainings the cabinet offers: today and two weeks more
MAX_DAYS = 60  # the longest notice about several days
NOTE_MAX = 300
LATE_WORD = timedelta(hours=1)  # a word that waited in the queue is still worth sending
DAILY_LIMIT = 20  # notices one account may send in a day


class AbsenceRepository(TenantRepository[Absence]):
    model = Absence


@dataclass(frozen=True)
class Coming:
    """A training that is still ahead, as the cabinet lists it."""

    training: Occurrence
    group: TrainingGroup
    notice: Absence | None  # the notice that covers it

    @property
    def key(self) -> str:
        return self.training.key


@dataclass(frozen=True)
class Said:
    """A notice with the training it is about, on the day and at the hour the training has
    now. ``training`` is ``None`` for a notice about several days, and when the training
    does not take place any more."""

    notice: Absence
    training: Occurrence | None = None

    @property
    def first_on(self) -> date:
        return self.training.day if self.training is not None else self.notice.first_on

    @property
    def last_on(self) -> date:
        return self.training.day if self.training is not None else self.notice.last_on

    @property
    def starts_at(self) -> str | None:
        return self.training.starts_at if self.training is not None else self.notice.starts_at


@dataclass(frozen=True)
class StaffRow(Said):
    """What the staff read: with the groups the viewer may see the sheets of."""

    athlete: Athlete = None  # type: ignore[assignment]
    groups: tuple[TrainingGroup, ...] = ()
    marks: MinorMarks | None = field(default=None, repr=False, compare=False)  # of the list

    @property
    def by_minor(self) -> bool:
        """Sent by the athlete's own account while under 18 (``portal.minors``)."""
        return self.marks.has(self.notice) if self.marks else sent_by_minor(self.notice)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _at(day: date, start: str | None, now: datetime) -> datetime:
    """The moment a training of the club's day begins; without an hour, the day's end."""
    if not start:
        return datetime.combine(day + timedelta(days=1), time(0), tzinfo=now.tzinfo)
    return datetime.combine(day, time.fromisoformat(start), tzinfo=now.tzinfo)


def planned(o: Occurrence) -> date:
    """The training's day by the schedule: it stays when the training is moved."""
    return o.change.held_on if o.change is not None else o.day


def _about(n: Absence, o: Occurrence) -> bool:
    """Is the notice about this training (whether it was taken back or not)?"""
    if n.days:
        return n.first_on <= o.day <= n.last_on
    if n.first_on != planned(o):
        return False
    # Or the slot was replaced by another one at the same hour.
    return n.training == o.slot.id or (
        n.group_id == o.slot.group_id and n.starts_at == o.slot.starts_at
    )


def _holds(n: Absence, begins: datetime) -> bool:
    """Said after the training began, or taken back before it, a notice says nothing
    about it."""
    if _aware(n.created_at) >= begins:
        return False
    return n.withdrawn_at is None or _aware(n.withdrawn_at) >= begins


def _touches(first: date, last: date) -> Any:
    """The notices that may be about these days: one about a single training keeps its
    day by the schedule, so a training moved here counts too."""
    c = TrainingSessionChange
    moved = exists().where(
        c.club_id == Absence.club_id,
        c.slot_id == Absence.training,
        c.held_on == Absence.first_on,
        c.deleted_at.is_(None),
        c.withdrawn_at.is_(None),
        c.new_date >= first,
        c.new_date <= last,
    )
    return or_(
        and_(Absence.first_on <= last, Absence.last_on >= first),
        and_(Absence.training != "", moved),
    )


def with_trainings(session: Session, club_id: str, notices: Iterable[Absence]) -> list[Said]:
    """Each notice with its training as the schedule has it now."""
    notices = list(notices)
    single = [n for n in notices if not n.days and n.group_id]
    held: list[Occurrence] = []
    if single:
        groups = sorted({str(n.group_id) for n in single})
        first, last = min(n.first_on for n in single), max(n.first_on for n in single)
        changes = sessions.changes_of(session, club_id, groups, first, last)
        days = [first, last, *(c.new_date for c in changes if c.new_date is not None)]
        slots = sessions.slots_of(session, club_id, groups)
        held = [o for o in sessions.expand(slots, changes, min(days), max(days)) if not o.struck]

    def training(n: Absence) -> Occurrence | None:
        if n.days:
            return None
        found = [o for o in held if _about(n, o)]
        return next((o for o in found if o.slot.id == n.training), found[0] if found else None)

    return [Said(n, training(n)) for n in notices]


def notices_of(
    session: Session,
    club_id: str,
    athlete_ids: Sequence[str],
    first: date,
    last: date,
    *,
    withdrawn: bool = False,
) -> list[Absence]:
    if not athlete_ids:
        return []
    stmt = select(Absence).where(
        Absence.club_id == club_id,
        Absence.deleted_at.is_(None),
        Absence.athlete_id.in_(list(athlete_ids)),
        _touches(first, last),
    )
    if not withdrawn:
        stmt = stmt.where(Absence.withdrawn_at.is_(None))
    return list(session.scalars(stmt.order_by(Absence.first_on, Absence.created_at, Absence.id)))


def _memberships(
    session: Session, club_id: str, athlete_ids: Sequence[str], first: date, last: date
) -> list[tuple[TrainingGroupMember, TrainingGroup]]:
    """The groups the athletes are in on some of these days."""
    if not athlete_ids:
        return []
    rows = session.execute(
        select(TrainingGroupMember, TrainingGroup)
        .join(TrainingGroup, TrainingGroup.id == TrainingGroupMember.group_id)
        .join(Athlete, Athlete.id == TrainingGroupMember.athlete_id)
        .where(
            TrainingGroupMember.club_id == club_id,
            TrainingGroupMember.athlete_id.in_(list(athlete_ids)),
            TrainingGroupMember.deleted_at.is_(None),
            TrainingGroupMember.joined_on <= last,
            or_(TrainingGroupMember.left_on.is_(None), TrainingGroupMember.left_on > first),
            TrainingGroup.club_id == club_id,
            TrainingGroup.deleted_at.is_(None),
            TrainingGroup.is_active.is_(True),
            Athlete.deleted_at.is_(None),
            Athlete.status != AthleteStatus.LEFT.value,
            Athlete.member_club_id == TrainingGroup.member_club_id,
        )
        .order_by(TrainingGroup.name)
    )
    return [(m, g) for m, g in rows]


def trainings(
    session: Session, club_id: str, athlete_id: str, first: date, last: date
) -> list[tuple[Occurrence, TrainingGroup]]:
    """The trainings of the athlete's groups that take place on these days, with the
    changes of single trainings applied (a cancelled one is not here, a moved one is on
    its new day)."""
    members = _memberships(session, club_id, [athlete_id], first, last)
    groups = {g.id: g for _m, g in members}
    spans = [(m.group_id, m.joined_on, m.left_on) for m, _g in members]
    return [
        (o, groups[o.slot.group_id])
        for o in sessions.trainings_between(session, club_id, list(groups), first, last)
        if not o.struck
        and any(
            g == o.slot.group_id and joined <= o.day and (left is None or left > o.day)
            for g, joined, left in spans
        )
    ]


def coming(session: Session, club_id: str, athlete: Athlete, now: datetime) -> list[Coming]:
    """What the cabinet offers: the trainings of today and the next two weeks that have
    not begun, each with the notice that covers it."""
    today = now.date()
    last = today + timedelta(days=AHEAD_DAYS)
    live = notices_of(session, club_id, [athlete.id], today, last)
    return [
        Coming(
            o,
            g,
            next((n for n in live if _about(n, o)), None),
        )
        for o, g in trainings(session, club_id, athlete.id, today, last)
        if _at(o.day, o.starts_at, now) > now
    ]


def last_start(session: Session, said: Said, now: datetime) -> datetime:
    """When the last training the notice is about begins: until then it can be taken
    back."""
    n = said.notice
    if not n.days:
        return _at(said.first_on, said.starts_at, now)
    held = [
        _at(o.day, o.starts_at, now)
        for o, _g in trainings(session, n.club_id, n.athlete_id, n.first_on, n.last_on)
    ]
    return max(held) if held else _at(n.last_on, None, now)


class CabinetAbsence:
    """The side of the athlete or the parent. The caller has checked the ownership
    (``PortalService.my_athlete``). Does not commit."""

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.repo = AbsenceRepository(session, ctx)

    def coming(self, athlete: Athlete) -> list[Coming]:
        return coming(self.session, self.ctx.club_id, athlete, self.ctx.local_now())

    def in_group(self, athlete: Athlete) -> bool:
        """Without a group nobody would read a notice, so none is offered."""
        today = self.ctx.today()
        last = today + timedelta(days=MAX_DAYS)
        return bool(_memberships(self.session, self.ctx.club_id, [athlete.id], today, last))

    def active(self, athlete: Athlete) -> list[Said]:
        """The notices that can still be taken back, the nearest first. A training that
        was cancelled needs no notice any more."""
        now = self.ctx.local_now()
        rows = notices_of(self.session, self.ctx.club_id, [athlete.id], now.date(), date.max)
        found = [
            s
            for s in with_trainings(self.session, self.ctx.club_id, rows)
            if (s.notice.days or s.training is not None) and last_start(self.session, s, now) > now
        ]
        return sorted(found, key=lambda s: (s.first_on, s.starts_at or ""))

    def said(self, notice: Absence) -> Said:
        return with_trainings(self.session, self.ctx.club_id, [notice])[0]

    def _clean_reason(self, reason: Any, note: Any, errors: dict[str, str]) -> tuple[str, Any]:
        reason = str(reason or "")
        if reason not in REASONS:
            errors["reason"] = "absence.error.reason"
        text = " ".join(str(note or "").split())
        if len(text) > NOTE_MAX:
            errors["note"] = "absence.error.note"
        return reason, text or None

    def _limit(self) -> None:
        sent = self.session.scalar(
            select(func.count(Absence.id)).where(
                Absence.club_id == self.ctx.club_id,
                Absence.created_by == self.ctx.actor.user_id,
                lately(Absence.created_at, timedelta(days=1), self.ctx.local_now().astimezone(UTC)),
            )
        )
        if int(sent or 0) >= DAILY_LIMIT:
            raise ValidationFailed({"_": "absence.error.limit"})

    def _add(self, athlete: Athlete, **values: Any) -> Absence:
        self._limit()
        notice = Absence(
            athlete_id=athlete.id,
            author_name=(self.ctx.actor.display_name or "")[:200],
            # The moment the checks were made at, in UTC like every stored one.
            created_at=self.ctx.local_now().astimezone(UTC),
            **values,
        )
        try:
            with savepoint(self.session):
                self.repo.add(notice)
                self.session.flush()
        except IntegrityError as exc:  # the same form sent twice
            raise ValidationFailed({"_": "absence.error.told"}) from exc
        bus.publish(
            self.session,
            AbsenceReported(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                notice_id=notice.id,
                athlete_id=athlete.id,
            ),
        )
        return notice

    def find(self, athlete: Athlete, key: str) -> Coming:
        """A training by its key ("<slot>:<day>"), while it is ahead."""
        found = next((c for c in self.coming(athlete) if c.key == key), None)
        if found is None:
            raise ValidationFailed({"training": "absence.error.training"})
        return found

    def skip(self, athlete: Athlete, key: str, reason: Any, note: Any) -> Absence:
        """The athlete will not come to one training."""
        errors: dict[str, str] = {}
        reason, text = self._clean_reason(reason, note, errors)
        c = self.find(athlete, key)
        if c.notice is not None:
            errors["_"] = "absence.error.told"
        if errors:
            raise ValidationFailed(errors)
        return self._add(
            athlete,
            group_id=c.group.id,
            training=c.training.slot.id,
            # As the schedule has it: the notice follows the training when it is moved.
            starts_at=c.training.slot.starts_at,
            first_on=planned(c.training),
            last_on=planned(c.training),
            reason=reason,
            note=text,
        )

    def skip_days(self, athlete: Athlete, first: Any, last: Any, reason: Any, note: Any) -> Absence:
        """The athlete will not come from ``first`` (today by default) to ``last``."""
        errors: dict[str, str] = {}
        reason, text = self._clean_reason(reason, note, errors)
        today = self.ctx.today()
        begin, end = _day(first) if first else today, _day(last)
        if begin is None or begin < today:
            errors["first_on"] = "absence.error.first"
        if end is None or (begin is not None and end < begin):
            errors["last_on"] = "absence.error.last"
        elif end > today + timedelta(days=MAX_DAYS):
            errors["last_on"] = "absence.error.long"
        if errors:
            raise ValidationFailed(errors)
        assert begin is not None and end is not None
        live = notices_of(self.session, self.ctx.club_id, [athlete.id], begin, end)
        if not _memberships(self.session, self.ctx.club_id, [athlete.id], begin, end):
            raise ValidationFailed({"_": "absence.error.group"})
        if end == today and self._begun(athlete):
            raise ValidationFailed({"last_on": "absence.error.begun"})
        if any(n.days and n.first_on <= begin and n.last_on >= end for n in live):
            raise ValidationFailed({"_": "absence.error.told"})
        return self._add(athlete, first_on=begin, last_on=end, reason=reason, note=text)

    def _begun(self, athlete: Athlete) -> bool:
        """Has the last training of today begun already?"""
        now = self.ctx.local_now()
        today = now.date()
        starts = [
            _at(o.day, o.starts_at, now)
            for o, _g in trainings(self.session, self.ctx.club_id, athlete.id, today, today)
        ]
        return bool(starts) and max(starts) <= now

    def get(self, athlete: Athlete, notice_id: str) -> Absence:
        n = self.repo.get(notice_id)
        if n.athlete_id != athlete.id:
            raise NotFound(f"Absence {notice_id}")
        return n

    def withdraw(self, athlete: Athlete, notice_id: str) -> Absence:
        """Take the notice back: the athlete comes after all. Trainings that have begun
        keep it, so a long notice may be cut short; after the last one it is too late."""
        n = self.get(athlete, notice_id)
        if n.withdrawn_at is not None:
            return n
        now = self.ctx.local_now()
        if last_start(self.session, self.said(n), now) <= now:
            raise ValidationFailed({"_": "absence.error.late"})
        # The very moment the check above was made at, in UTC like every stored one.
        self.repo.update(n, {"withdrawn_at": now.astimezone(UTC)})
        self.session.flush()
        bus.publish(
            self.session,
            AbsenceWithdrawn(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                notice_id=n.id,
                athlete_id=athlete.id,
            ),
        )
        return n


def _day(raw: Any) -> date | None:
    if isinstance(raw, date):
        return raw
    try:
        return date.fromisoformat(str(raw or "").strip())
    except ValueError:
        return None


# ---- the staff ------------------------------------------------------------------------


def sheet_groups(session: Session, ctx: ClubContext) -> dict[str, TrainingGroup]:
    """The groups whose marking sheet the viewer may open, by id."""
    svc: GroupService = group_service(session, ctx)
    if not svc.perms.can(f"{GROUP}.read") or not svc.attendance_access().read:
        return {}
    return {g.id: g for g in svc.groups()}


class StaffAbsence:
    """What the coach and the administrator read. Nothing here writes."""

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.groups = sheet_groups(session, ctx)

    def require(self) -> None:
        svc = group_service(self.session, self.ctx)
        if not svc.perms.can(f"{GROUP}.read") or not svc.attendance_access().read:
            raise PermissionDenied("attendance.read")

    def _rows(self, notices: Iterable[Absence]) -> list[StaffRow]:
        notices = list(notices)
        if not notices or not self.groups:
            return []
        ids = list({n.athlete_id for n in notices})
        athletes = {
            a.id: a
            for a in self.session.scalars(
                scoped(
                    select(Athlete).where(
                        Athlete.club_id == self.ctx.club_id,
                        Athlete.deleted_at.is_(None),
                        Athlete.id.in_(ids),
                    ),
                    self.ctx,
                )
            )
        }
        said = with_trainings(self.session, self.ctx.club_id, notices)
        first, last = min(s.first_on for s in said), max(s.last_on for s in said)
        inside: dict[str, list[tuple[TrainingGroupMember, TrainingGroup]]] = {}
        for m, g in _memberships(self.session, self.ctx.club_id, ids, first, last):
            if g.id in self.groups:
                inside.setdefault(m.athlete_id, []).append((m, g))
        rows = []
        marks = MinorMarks(notices)
        for s in said:
            athlete = athletes.get(s.notice.athlete_id)
            if athlete is None:
                continue
            found = tuple(
                g
                for m, g in inside.get(athlete.id, [])
                if (s.notice.days or g.id == s.notice.group_id)
                and m.joined_on <= s.last_on
                and (m.left_on is None or m.left_on > s.first_on)
            )
            if found:
                rows.append(StaffRow(s.notice, s.training, athlete, found, marks))
        return rows

    def upcoming(self, days: int = AHEAD_DAYS) -> list[StaffRow]:
        """The notices in force from today on, by day and name."""
        today = self.ctx.today()
        last = today + timedelta(days=days)
        stmt = select(Absence).where(
            Absence.club_id == self.ctx.club_id,
            Absence.deleted_at.is_(None),
            Absence.withdrawn_at.is_(None),
            _touches(today, last),
        )
        rows = [
            r
            for r in self._rows(self.session.scalars(stmt))
            if r.notice.days or (r.training is not None and today <= r.training.day <= last)
        ]
        return sorted(
            rows,
            key=lambda r: (max(r.first_on, today), r.starts_at or "", r.athlete.sort_name),
        )

    def get(self, notice_id: str) -> StaffRow:
        n = AbsenceRepository(self.session, self.ctx).get(notice_id)
        rows = self._rows([n])
        if not rows:
            raise NotFound(f"Absence {notice_id}")
        return rows[0]

    def missing_on(self, day: date) -> list[Athlete]:
        """Whose training of ``day`` in a group of the viewer's is covered by a notice."""
        found: dict[str, Athlete] = {}
        now = self.ctx.local_now()
        held = [
            o
            for o in sessions.trainings_between(
                self.session, self.ctx.club_id, list(self.groups), day, day
            )
            if not o.struck
        ]
        for r in self.upcoming(0):
            mine = {g.id for g in r.groups}
            if any(
                o.slot.group_id in mine
                and _about(r.notice, o)
                and _holds(r.notice, _at(o.day, o.starts_at, now))
                for o in held
            ):
                found.setdefault(r.athlete.id, r.athlete)
        return list(found.values())


def _leaders(session: Session, notice: Absence) -> list[tuple[str, ...]]:
    """Per training ahead the notice is about, who leads it, the first being the one to
    tell: the substitute, the group's coach, the responsible person."""
    now = club_local_now(session, notice.club_id)
    said = with_trainings(session, notice.club_id, [notice])[0]
    return [
        tuple(u for u in (o.substitute_id, g.coach_user_id, g.responsible_user_id) if u)
        for o, g in trainings(
            session, notice.club_id, notice.athlete_id, said.first_on, said.last_on
        )
        if _about(notice, o) and _at(o.day, o.starts_at, now) > now - LATE_WORD
    ]


def may_read(session: Session, notice: Absence, user_ids: Iterable[str]) -> set[str]:
    """Who of these is active staff and may open the notice with their own rights."""
    ids = set(user_ids)
    if not ids:
        return set()
    access = ModuleAccess(session, notice.club_id)
    rows = session.scalars(
        select(UserClub)
        .join(User, User.id == UserClub.user_id)
        .where(
            UserClub.club_id == notice.club_id,
            UserClub.user_id.in_(ids),
            User.deleted_at.is_(None),
            User.is_active.is_(True),
        )
    )
    allowed = set()
    for row in rows:
        if row.tier not in STAFF_ROLES or not access.is_enabled(MODULE, row.tier):
            continue
        ctx = ClubContext(notice.club_id, Actor(row.user_id, None, notice.club_id, row.tier))
        try:
            StaffAbsence(session, ctx).get(notice.id)
        except NotFound:
            continue
        allowed.add(row.user_id)
    return allowed


def readers(session: Session, notice: Absence) -> list[str]:
    """Whom to tell: one person per training, the first of its leaders who may read it."""
    if notice.withdrawn_at is not None or notice.deleted_at is not None:
        return []
    chains = _leaders(session, notice)
    allowed = may_read(session, notice, {u for chain in chains for u in chain})
    told = {next((u for u in chain if u in allowed), None) for chain in chains}
    return sorted(u for u in told if u)


def readers_back(session: Session, notice: Absence, told: Iterable[str]) -> list[str]:
    """Who of those told about the notice is to hear that the athlete comes after all:
    nobody once its trainings are over."""
    if notice.withdrawn_at is None or notice.deleted_at is not None:
        return []
    return sorted(may_read(session, notice, told)) if _leaders(session, notice) else []


# ---- attendance.absence_notice ----------------------------------------------------------


def reason_text(n: Absence, t: Any) -> str:
    """The reason in words, with the person's own text: "Illness: a cold"."""
    label = str(t.gettext(f"absence.reason.{n.reason}"))
    if not n.note:
        return label
    return n.note if n.reason == "other" else f"{label}: {n.note}"


def reasons(
    session: Session, club_id: str, source: str, day: date, start: str, athlete_ids: Sequence[str]
) -> dict[str, str]:
    """``AbsenceNotice.reasons`` for the marking sheet of a group. The caller has checked
    the right to the sheet."""
    kind, _, group_id = source.partition(":")
    if kind != "group" or not group_id or not ModuleAccess(session, club_id).is_enabled(MODULE):
        return {}
    held = [
        o
        for o in sessions.trainings_between(session, club_id, [group_id], day, day)
        if not o.struck and (not start or o.starts_at == start)
    ]
    begins = _at(day, start or None, club_local_now(session, club_id))
    t = get_translator("uk")
    found: dict[str, str] = {}
    ids = list(athlete_ids)
    for i in range(0, len(ids), 500):
        for n in notices_of(session, club_id, ids[i : i + 500], day, day, withdrawn=True):
            # An extra training is on no schedule: only the word about days covers it.
            about = n.first_on <= day <= n.last_on if n.days else any(_about(n, o) for o in held)
            if not (about and _holds(n, begins)):
                continue
            # A word about this very training says more than one about the week.
            if n.athlete_id not in found or not n.days:
                found[n.athlete_id] = reason_text(n, t)
    return found


# ---- athlete.expected -------------------------------------------------------------------


def expected_since(
    session: Session, club_id: str, athlete_ids: Sequence[str], first: date, today: date
) -> dict[str, date]:
    """``ExpectedSource.since``: the day after the last one the family said beforehand the
    athlete would not come on; tomorrow while such a word holds today. A word taken back
    counts for the days before that; one about days still ahead says nothing yet."""
    out: dict[str, date] = {}
    ids = list(athlete_ids)
    now = club_local_now(session, club_id)
    for i in range(0, len(ids), 500):
        notices = notices_of(session, club_id, ids[i : i + 500], first, today, withdrawn=True)
        for s in with_trainings(session, club_id, notices):
            back = s.notice.withdrawn_at
            if s.notice.days:
                last = min(s.notice.last_on, today)
                if back is not None:
                    taken = _aware(back).astimezone(now.tzinfo).date()
                    last = min(last, taken - timedelta(days=1))
                if last < s.notice.first_on:
                    continue
            elif back is not None or s.training is None or s.training.day > today:
                continue
            else:
                last = s.training.day
            free = last + timedelta(days=1)
            out[s.notice.athlete_id] = max(out.get(s.notice.athlete_id, free), free)
    return out
