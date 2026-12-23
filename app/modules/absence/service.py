"""Absence notices: which trainings are ahead, saying "I will not come", taking it back,
and who of the staff may read it.

The cabinet's side checks that the account owns the athlete (the portal) and reads by club
and athlete. The staff's side is bound to the group's marking sheet: whoever may not open
the sheet of a group sees no notice about its trainings, because a reason may be an
illness.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import club_local_now
from app.core.context import Actor, ClubContext
from app.core.db import savepoint, utcnow
from app.core.errors import ValidationFailed
from app.core.events.bus import bus
from app.core.i18n import get_translator
from app.core.models import STAFF_ROLES, User, UserClub
from app.core.modules.registry import ModuleAccess
from app.core.rbac.service import PermissionDenied
from app.core.tenancy import NotFound, TenantRepository
from app.modules.absence.events import AbsenceReported
from app.modules.absence.models import Absence
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.queries import scoped
from app.modules.groups import sessions
from app.modules.groups.models import TrainingGroup, TrainingGroupMember
from app.modules.groups.service import GROUP, GroupService, group_service
from app.modules.groups.sessions import Occurrence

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
        return f"{self.training.slot.id}:{self.training.day.isoformat()}"


@dataclass(frozen=True)
class StaffRow:
    """A notice with the groups the viewer may see the sheets of."""

    notice: Absence
    athlete: Athlete
    groups: tuple[TrainingGroup, ...]


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _at(day: date, start: str | None, now: datetime) -> datetime:
    """The moment a training of the club's day begins; without an hour, the day's end."""
    if not start:
        return datetime.combine(day + timedelta(days=1), time(0), tzinfo=now.tzinfo)
    return datetime.combine(day, time.fromisoformat(start), tzinfo=now.tzinfo)


def _about(n: Absence, group_id: str, slot_id: str | None, day: date, start: str) -> bool:
    """Is the notice about this training (whether it was taken back or not)?"""
    if n.days:
        return n.first_on <= day <= n.last_on
    if n.first_on != day:
        return False
    if slot_id is not None and n.training == slot_id:
        return True
    # The slot was replaced by another one at the same hour, or the sheet has no hour.
    return n.group_id == group_id and (not start or n.starts_at == start)


def _holds(n: Absence, begins: datetime) -> bool:
    """Taken back before the training began, a notice says nothing about it."""
    return n.withdrawn_at is None or _aware(n.withdrawn_at) >= begins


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
        Absence.first_on <= last,
        Absence.last_on >= first,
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
            next((n for n in live if _about(n, g.id, o.slot.id, o.day, o.starts_at)), None),
        )
        for o, g in trainings(session, club_id, athlete.id, today, last)
        if _at(o.day, o.starts_at, now) > now
    ]


def last_start(session: Session, n: Absence, now: datetime) -> datetime:
    """When the last training the notice is about begins: until then it can be taken
    back."""
    held = [
        _at(o.day, o.starts_at, now)
        for o, g in trainings(session, n.club_id, n.athlete_id, n.first_on, n.last_on)
        if _about(n, g.id, o.slot.id, o.day, o.starts_at)
    ]
    return max(held) if held else _at(n.last_on, n.starts_at, now)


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

    def active(self, athlete: Athlete) -> list[Absence]:
        """The notices that can still be taken back, the nearest first."""
        now = self.ctx.local_now()
        rows = notices_of(self.session, self.ctx.club_id, [athlete.id], now.date(), date.max)
        return [n for n in rows if last_start(self.session, n, now) > now]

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
                Absence.created_at >= utcnow() - timedelta(days=1),
            )
        )
        if int(sent or 0) >= DAILY_LIMIT:
            raise ValidationFailed({"_": "absence.error.limit"})

    def _add(self, athlete: Athlete, **values: Any) -> Absence:
        self._limit()
        notice = Absence(
            athlete_id=athlete.id,
            author_name=(self.ctx.actor.display_name or "")[:200],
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
            starts_at=c.training.starts_at,
            first_on=c.training.day,
            last_on=c.training.day,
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
        if any(n.days and n.first_on <= begin and n.last_on >= end for n in live):
            raise ValidationFailed({"_": "absence.error.told"})
        return self._add(athlete, first_on=begin, last_on=end, reason=reason, note=text)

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
        if last_start(self.session, n, now) <= now:
            raise ValidationFailed({"_": "absence.error.late"})
        # The very moment the check above was made at, in UTC like every stored one.
        self.repo.update(n, {"withdrawn_at": now.astimezone(UTC)})
        self.session.flush()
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
        first, last = min(n.first_on for n in notices), max(n.last_on for n in notices)
        inside: dict[str, list[tuple[TrainingGroupMember, TrainingGroup]]] = {}
        for m, g in _memberships(self.session, self.ctx.club_id, ids, first, last):
            if g.id in self.groups:
                inside.setdefault(m.athlete_id, []).append((m, g))
        rows = []
        for n in notices:
            athlete = athletes.get(n.athlete_id)
            if athlete is None:
                continue
            if n.days:
                found = tuple(
                    g
                    for m, g in inside.get(n.athlete_id, [])
                    if m.joined_on <= n.last_on and (m.left_on is None or m.left_on > n.first_on)
                )
            else:
                one = self.groups.get(n.group_id or "")
                found = (one,) if one is not None else ()
            if found:
                rows.append(StaffRow(n, athlete, found))
        return rows

    def upcoming(self, days: int = AHEAD_DAYS) -> list[StaffRow]:
        """The notices in force from today on, by day and name."""
        today = self.ctx.today()
        stmt = select(Absence).where(
            Absence.club_id == self.ctx.club_id,
            Absence.deleted_at.is_(None),
            Absence.withdrawn_at.is_(None),
            Absence.last_on >= today,
            Absence.first_on <= today + timedelta(days=days),
        )
        rows = self._rows(self.session.scalars(stmt))
        return sorted(
            rows,
            key=lambda r: (
                max(r.notice.first_on, today),
                r.notice.starts_at or "",
                r.athlete.sort_name,
            ),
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
        held = {
            (o.slot.group_id, o.slot.id): o
            for o in sessions.trainings_between(
                self.session, self.ctx.club_id, list(self.groups), day, day
            )
            if not o.struck
        }
        for r in self.upcoming(0):
            mine = {g.id for g in r.groups}
            if any(
                g in mine and _about(r.notice, g, slot, day, o.starts_at)
                for (g, slot), o in held.items()
            ):
                found.setdefault(r.athlete.id, r.athlete)
        return list(found.values())


def _leaders(session: Session, notice: Absence) -> list[tuple[str, ...]]:
    """Per training ahead the notice is about, who leads it, the first being the one to
    tell: the substitute, the group's coach, the responsible person."""
    now = club_local_now(session, notice.club_id)
    return [
        tuple(u for u in (o.substitute_id, g.coach_user_id, g.responsible_user_id) if u)
        for o, g in trainings(
            session, notice.club_id, notice.athlete_id, notice.first_on, notice.last_on
        )
        if _about(notice, g.id, o.slot.id, o.day, o.starts_at)
        and _at(o.day, o.starts_at, now) > now - LATE_WORD
    ]


def readers(session: Session, notice: Absence) -> list[str]:
    """Whom to tell: one person per training, the first of its leaders who is active staff
    and may open the notice with their own rights."""
    if notice.withdrawn_at is not None or notice.deleted_at is not None:
        return []
    chains = _leaders(session, notice)
    ids = {u for chain in chains for u in chain}
    if not ids:
        return []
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
    told = {next((u for u in chain if u in allowed), None) for chain in chains}
    return sorted(u for u in told if u)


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
    held = sessions.trainings_between(session, club_id, [group_id], day, day)
    slot = next((o.slot.id for o in held if not o.struck and o.starts_at == start), None)
    begins = _at(day, start or None, club_local_now(session, club_id))
    t = get_translator("uk")
    found: dict[str, str] = {}
    ids = list(athlete_ids)
    for i in range(0, len(ids), 500):
        for n in notices_of(session, club_id, ids[i : i + 500], day, day, withdrawn=True):
            if not (_about(n, group_id, slot, day, start) and _holds(n, begins)):
                continue
            # A word about this very training says more than one about the week.
            if n.athlete_id not in found or not n.days:
                found[n.athlete_id] = reason_text(n, t)
    return found
