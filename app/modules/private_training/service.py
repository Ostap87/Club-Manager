"""Private trainings: who sees which, validation, the statuses and what they write off.

Visibility: an administrator sees every private training of the club; everybody else
only those they coach, whatever their level of ``private_training`` is. Athletes are named
to those who may see them (the coach's member clubs), the others are only counted.

The write-off is not an action. A held training is a visit of each of its athletes
(``held_visits``, the extension point ``athlete.training_visits``) and the membership module
counts the visits every time: marking "held" twice cannot charge twice, and any other
status, a correction of the athletes or the day, a deletion and a restore show up at once.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, time, timedelta
from typing import Any

from sqlalchemy import Select, false, func, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.models import LEADING_CLUB_ROLES, User, UserClub
from app.core.modules.registry import ModuleAccess
from app.core.rbac.admin_rights import kept_hidden, visible_users
from app.core.rbac.permissions import Role
from app.core.rbac.service import PermissionService
from app.core.tenancy import TenantRepository
from app.core.ui import module_hidden
from app.modules.athletes.extensions import DayTraining, TrainingVisit
from app.modules.athletes.models import Athlete, AthleteStatus, Discipline
from app.modules.athletes.queries import scoped
from app.modules.athletes.service import DisciplineService
from app.modules.membership import trainings
from app.modules.membership.service import MEMBERSHIP
from app.modules.membership.trainings import Charge
from app.modules.private_training.models import (
    PrivateTraining,
    PrivateTrainingAthlete,
    TrainingStatus,
)

PRIVATE = "private_training"
MEMBERSHIP_MODULE = "membership"
PATH = "/private-trainings"
STATUSES = tuple(s.value for s in TrainingStatus)
STATUS_TONE = {"planned": "accent", "held": "success", "cancelled": "muted"}
PLACE_MAX, NOTE_MAX, ATHLETES_MAX = 120, 2000, 30
PROFILE_ROWS = 50  # the latest ones on the athlete profile
MIN_LENGTH, MAX_LENGTH, DEFAULT_LENGTH = 5, 600, 60  # minutes
FIRST_YEAR, LAST_YEAR = 2000, 2100
PERIOD_BACK, PERIOD_AHEAD, MAX_PERIOD_DAYS = 30, 30, 366


class PrivateTrainingRepository(TenantRepository[PrivateTraining]):
    model = PrivateTraining

    def query(self, *, include_deleted: bool | None = None) -> Select[tuple[PrivateTraining]]:
        stmt = super().query(include_deleted=include_deleted)
        actor = self.ctx.actor
        if actor.is_admin:
            return stmt
        own = PrivateTraining.coach_user_id == actor.user_id if actor.user_id else false()
        return stmt.where(own)


class _ParticipantRepo(TenantRepository[PrivateTrainingAthlete]):
    model = PrivateTrainingAthlete


@dataclass(frozen=True)
class TrainingFilter:
    date_from: date
    date_to: date
    status: str = ""
    coach_user_id: str = ""
    athletes: Select[tuple[str]] | None = None  # with one of them taking part

    @classmethod
    def parse(cls, params: Mapping[str, str], today: date) -> TrainingFilter:
        """The asked period (default: a month back and a month ahead); a date that is
        missing or no date takes the default, a period is a year at most."""

        def day(key: str) -> date | None:
            found = parse_day(params.get(key))
            return found if found is not None and in_range(found) else None

        start, to = day("from"), day("to")
        if start is None:
            start = min(today, to or today) - timedelta(days=PERIOD_BACK)
        if to is None:
            to = max(today, start) + timedelta(days=PERIOD_AHEAD)
        if start > to:
            start, to = to, start
        start = max(start, to - timedelta(days=MAX_PERIOD_DAYS))
        status = params.get("status", "")
        return cls(
            start,
            to,
            status if status in STATUSES else "",
            params.get("coach", "").strip()[:26],
        )


@dataclass(frozen=True)
class Participant:
    athlete: Athlete
    # What the training does to the athlete's membership; None: memberships are off, the
    # training is cancelled, or there is nothing to say.
    charge: Charge | None = None


@dataclass
class TrainingRow:
    """A private training as a page, the API and «Сьогодні» show it."""

    training: PrivateTraining
    coach: User | None  # None also when the viewer may not see that account
    discipline: str
    participants: list[Participant] = field(default_factory=list)
    hidden: int = 0  # athletes the viewer may not see
    deleted: int = 0  # athletes whose record is deleted; they come back when it is restored
    coach_hidden: bool = False  # there is a coach the viewer may not see
    late: bool = False  # still planned, and its day has passed
    # The plan and the trainings left are membership data: for those who may read it.
    charge_details: bool = False

    @property
    def ends_at(self) -> str:
        return self.training.ends_at


def parse_day(raw: Any) -> date | None:
    try:
        return date.fromisoformat(str(raw or "").strip()[:10])
    except ValueError:
        return None


def in_range(day: date) -> bool:
    return FIRST_YEAR <= day.year <= LAST_YEAR


def parse_time(raw: Any) -> str | None:
    """ "18:00", "18:00:00" or "9:30" as "HH:MM"; None when it is not a time."""
    text = str(raw or "").strip()
    if text[1:2] == ":":
        text = "0" + text
    if len(text) < 5:
        return None
    try:
        return time.fromisoformat(text).strftime("%H:%M")
    except ValueError:
        return None


def held_visits(
    session: Session, club_id: str, athlete_ids: Sequence[str], first: date, last: date
) -> list[TrainingVisit]:
    """``athlete.training_visits``: the held private trainings, oldest first. For another
    module's arithmetic; it takes no viewer."""
    found: list[tuple[tuple[date, str, str], TrainingVisit]] = []
    ids = list(athlete_ids)
    for i in range(0, len(ids), 500):
        rows = session.execute(
            select(
                PrivateTrainingAthlete.athlete_id,
                PrivateTraining.id,
                PrivateTraining.held_on,
                PrivateTraining.starts_at,
                PrivateTraining.coach_user_id,
                PrivateTraining.place,
                Discipline.name,
            )
            .join(PrivateTraining, PrivateTraining.id == PrivateTrainingAthlete.training_id)
            .outerjoin(Discipline, Discipline.id == PrivateTraining.discipline_id)
            .where(
                PrivateTraining.club_id == club_id,
                PrivateTraining.deleted_at.is_(None),
                PrivateTraining.status == TrainingStatus.HELD.value,
                PrivateTraining.held_on >= first,
                PrivateTraining.held_on <= last,
                PrivateTrainingAthlete.deleted_at.is_(None),
                PrivateTrainingAthlete.takes_part.is_(True),
                PrivateTrainingAthlete.athlete_id.in_(ids[i : i + 500]),
            )
        )
        for athlete_id, tid, held_on, starts_at, coach_id, place, discipline in rows:
            visit = _visit(tid, athlete_id, held_on, starts_at, coach_id, place, discipline)
            found.append(((held_on, starts_at, tid), visit))
    found.sort(key=lambda pair: pair[0])
    return [visit for _key, visit in found]


def _visit(
    training_id: str,
    athlete_id: str,
    on: date,
    starts_at: str = "",
    coach_id: str | None = None,
    place: str | None = None,
    discipline: str | None = None,
) -> TrainingVisit:
    return TrainingVisit(
        athlete_id=athlete_id,
        on=on,
        training_id=training_id,
        member_club_id="",  # a private training belongs to its coach, not to a member club
        label=" · ".join(p for p in (discipline, place, starts_at) if p),
        href=f"{PATH}/{training_id}",
        private=True,
        coach_user_id=coach_id or "",
    )


class PrivateTrainingService:
    def __init__(
        self, session: Session, ctx: ClubContext, perms: PermissionService | None = None
    ) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms or PermissionService(session, ctx.actor)
        self.repo = PrivateTrainingRepository(session, ctx)
        self.participants = _ParticipantRepo(session, ctx)

    # ---- choices of the form ------------------------------------------------------------

    def coaches(self, training: PrivateTraining | None = None) -> list[User]:
        """Whom the viewer may put as the coach: an administrator any coach or
        administrator of the club they may see (plus the training's own coach when that
        account is off), everybody else only themselves."""
        actor = self.ctx.actor
        staff = (
            select(User)
            .join(UserClub, UserClub.user_id == User.id)
            .where(
                UserClub.club_id == self.ctx.club_id,
                UserClub.role.in_((Role.COACH.value, Role.ADMIN.value)),
                User.is_active.is_(True),
                User.deleted_at.is_(None),
            )
            .order_by(User.display_name)
        )
        if not actor.is_admin:
            return list(self.session.scalars(staff.where(User.id == actor.user_id)))
        found = list(
            self.session.scalars(
                staff.where(visible_users(actor), UserClub.club_role.in_(LEADING_CLUB_ROLES))
            )
        )
        own = training.coach_user_id if training is not None else None
        if own and own not in {u.id for u in found} and not self.coach_hidden(training):
            user = self.session.get(User, own)
            if user is not None:
                found.append(user)
        return found

    def coach_hidden(self, training: PrivateTraining | None) -> bool:
        """The training's coach is an account the viewer may not see: the form does not
        offer it, and saving the form keeps it."""
        own = training.coach_user_id if training is not None else None
        return bool(own and kept_hidden(self.session, self.ctx.actor, [own]))

    def disciplines(self, training: PrivateTraining | None = None) -> list[Discipline]:
        """The active disciplines plus the training's own one when it was switched off."""
        items = list(DisciplineService(self.session, self.ctx).list(active_only=True))
        own = training.discipline_id if training is not None else None
        if own and own not in {d.id for d in items}:
            found = self.session.get(Discipline, own)
            if found is not None and found.club_id == self.ctx.club_id:
                items.append(found)
        return items

    def athletes(self, training: PrivateTraining | None = None) -> list[Athlete]:
        """Athletes the viewer may choose: visible and not left, plus the training's own."""
        current = set(self.live_ids(training)) if training is not None else set()
        stmt = scoped(
            select(Athlete).where(
                Athlete.club_id == self.ctx.club_id,
                Athlete.deleted_at.is_(None),
                (Athlete.status != AthleteStatus.LEFT.value) | Athlete.id.in_(current),
            ),
            self.ctx,
        )
        return list(self.session.scalars(stmt.order_by(Athlete.sort_name)))

    # ---- reading ------------------------------------------------------------------------

    def get(self, training_id: str) -> PrivateTraining:
        return self.repo.get(training_id)

    @staticmethod
    def live_ids(training: PrivateTraining) -> list[str]:
        return [p.athlete_id for p in training.participants if p.takes_part and not p.deleted_at]

    def filter_coaches(self) -> list[User]:
        """Whose trainings an administrator can choose: the coaches of the club's private
        trainings, without the accounts the viewer may not see."""
        if not self.ctx.actor.is_admin:
            return []
        used = self.repo.query().with_only_columns(PrivateTraining.coach_user_id)
        stmt = select(User).where(User.id.in_(used), visible_users(self.ctx.actor))
        return list(self.session.scalars(stmt.order_by(User.display_name, User.id)))

    def rows(self, f: TrainingFilter) -> list[TrainingRow]:
        """The trainings of the filter in the order of ``ids``."""
        return self.of_ids(self.ids(f))

    def of_ids(self, ids: Sequence[str]) -> list[TrainingRow]:
        """The rows of these trainings, in this order."""
        found: dict[str, PrivateTraining] = {}
        for i in range(0, len(ids), 500):
            stmt = self.repo.query().where(PrivateTraining.id.in_(ids[i : i + 500]))
            found.update((t.id, t) for t in self.repo.list(stmt))
        return self.view(found[i] for i in ids if i in found)

    def ids(self, f: TrainingFilter) -> list[str]:
        """The trainings of the period: the planned ones first, the nearest on top (the
        ones nobody has closed yet before them), then the others from the newest."""
        self.perms.require(f"{PRIVATE}.read")
        if kept_hidden(self.session, self.ctx.actor, [f.coach_user_id]):
            return []  # as for an id nobody has: the answer would tell whose they are
        stmt = self.repo.query().where(PrivateTraining.held_on.between(f.date_from, f.date_to))
        if f.status:
            stmt = stmt.where(PrivateTraining.status == f.status)
        if f.coach_user_id:
            stmt = stmt.where(PrivateTraining.coach_user_id == f.coach_user_id)
        if f.athletes is not None:
            stmt = stmt.where(PrivateTraining.id.in_(self._taking_part(f.athletes)))
        order = (PrivateTraining.held_on, PrivateTraining.starts_at, PrivateTraining.id)
        light = stmt.with_only_columns(PrivateTraining.id, PrivateTraining.status)
        rows = self.session.execute(light.order_by(*order)).all()
        planned = [i for i, status in rows if status == TrainingStatus.PLANNED.value]
        closed = [i for i, status in rows if status != TrainingStatus.PLANNED.value]
        return [*planned, *reversed(closed)]

    def row(self, training_id: str) -> TrainingRow:
        self.perms.require(f"{PRIVATE}.read")
        return self.view([self.get(training_id)])[0]

    def of_day(self, day: date, coach_user_id: str = "") -> list[TrainingRow]:
        """The private trainings of one day in the order of the day, the cancelled ones
        too, within what the viewer sees; ``coach_user_id``: of that coach only."""
        self.perms.require(f"{PRIVATE}.read")
        stmt = self.repo.query().where(PrivateTraining.held_on == day)
        if coach_user_id:
            stmt = stmt.where(PrivateTraining.coach_user_id == coach_user_id)
        stmt = stmt.order_by(PrivateTraining.starts_at, PrivateTraining.id)
        return self.view(self.repo.list(stmt))

    def _taking_part(self, athletes: Any) -> Select[tuple[str]]:
        """The trainings one of ``athletes`` (ids or their query) takes part in."""
        return select(PrivateTrainingAthlete.training_id).where(
            PrivateTrainingAthlete.club_id == self.ctx.club_id,
            PrivateTrainingAthlete.athlete_id.in_(athletes),
            PrivateTrainingAthlete.deleted_at.is_(None),
            PrivateTrainingAthlete.takes_part.is_(True),
        )

    def _with(self, athlete: Athlete) -> Select[tuple[PrivateTraining]]:
        return self.repo.query().where(PrivateTraining.id.in_(self._taking_part([athlete.id])))

    def counts_of(self, athlete: Athlete) -> dict[str, int]:
        """How many of the athlete's private trainings the viewer sees, by status."""
        self.perms.require(f"{PRIVATE}.read")
        stmt = self._with(athlete).with_only_columns(PrivateTraining.status, func.count())
        rows = self.session.execute(stmt.group_by(PrivateTraining.status))
        return {status: n for status, n in rows}

    def of_athlete(self, athlete: Athlete, limit: int = PROFILE_ROWS) -> list[TrainingRow]:
        """The athlete's private trainings the viewer sees, the newest first."""
        self.perms.require(f"{PRIVATE}.read")
        stmt = (
            self._with(athlete)
            .order_by(PrivateTraining.held_on.desc(), PrivateTraining.starts_at.desc())
            .limit(limit)
        )
        return self.view(self.repo.list(stmt))

    def held_with(self, athlete: Athlete) -> list[tuple[PrivateTraining, str]]:
        """Every held private training of the athlete the viewer sees, the newest first, with
        the name of its coach (empty: the account may not be seen)."""
        self.perms.require(f"{PRIVATE}.read")
        found = list(
            self.repo.list(
                self._with(athlete)
                .where(PrivateTraining.status == TrainingStatus.HELD.value)
                .order_by(PrivateTraining.held_on.desc(), PrivateTraining.starts_at.desc())
            )
        )
        ids = {x.coach_user_id for x in found if x.coach_user_id}
        seen = ids - set(kept_hidden(self.session, self.ctx.actor, ids))
        rows = self.session.execute(select(User.id, User.display_name).where(User.id.in_(seen)))
        names = {user_id: name for user_id, name in rows}
        return [(x, names.get(x.coach_user_id or "", "")) for x in found]

    def view(self, items: Iterable[PrivateTraining]) -> list[TrainingRow]:
        items = list(items)
        athlete_ids = {a for t in items for a in self.live_ids(t)}
        athletes, deleted = self._people(athlete_ids)
        coach_ids = {t.coach_user_id for t in items if t.coach_user_id}
        hidden = set(kept_hidden(self.session, self.ctx.actor, coach_ids))
        coaches = {
            u.id: u
            for u in self.session.scalars(select(User).where(User.id.in_(coach_ids - hidden)))
        }
        names = {
            d.id: d.name
            for d in self.session.scalars(
                select(Discipline).where(
                    Discipline.club_id == self.ctx.club_id,
                    Discipline.id.in_({t.discipline_id for t in items if t.discipline_id}),
                )
            )
        }
        charges = self._charges(items, athletes)
        details = self._reads_memberships()
        today = self.ctx.today()
        out = []
        for t in items:
            ids = self.live_ids(t)
            gone = sum(a in deleted for a in ids)
            seen = sorted((athletes[a] for a in ids if a in athletes), key=lambda a: a.sort_name)
            out.append(
                TrainingRow(
                    training=t,
                    coach=coaches.get(t.coach_user_id or ""),
                    discipline=names.get(t.discipline_id or "", ""),
                    participants=[Participant(a, charges.get((t.id, a.id))) for a in seen],
                    hidden=len(ids) - len(seen) - gone,
                    deleted=gone,
                    coach_hidden=t.coach_user_id in hidden,
                    late=t.status == TrainingStatus.PLANNED.value and t.held_on < today,
                    charge_details=details,
                )
            )
        return out

    def _people(self, athlete_ids: Iterable[str]) -> tuple[dict[str, Athlete], set[str]]:
        """The athletes the viewer sees, by id, and the ids of the deleted ones."""
        ids = list(athlete_ids)
        seen: dict[str, Athlete] = {}
        deleted: set[str] = set()
        for i in range(0, len(ids), 500):
            mine = select(Athlete).where(
                Athlete.club_id == self.ctx.club_id, Athlete.id.in_(ids[i : i + 500])
            )
            live = scoped(mine.where(Athlete.deleted_at.is_(None)), self.ctx)
            seen.update({a.id: a for a in self.session.scalars(live)})
            deleted.update(
                self.session.scalars(
                    mine.where(Athlete.deleted_at.is_not(None)).with_only_columns(Athlete.id)
                )
            )
        return seen, deleted

    def _charges(
        self, items: Iterable[PrivateTraining], athletes: Mapping[str, Athlete]
    ) -> dict[tuple[str, str], Charge]:
        """What the trainings write off, for the athletes the viewer sees. Nothing while
        the memberships are off for the club."""
        if not self.memberships_on():
            return {}
        visits = [
            _visit(t.id, a, t.held_on)
            for t in items
            if t.status != TrainingStatus.CANCELLED.value
            for a in self.live_ids(t)
            if a in athletes
        ]
        if not visits:
            return {}
        planned = self._planned({v.athlete_id for v in visits})
        return trainings.private_charges(self.session, self.ctx.club_id, visits, planned)

    def _planned(self, athlete_ids: Iterable[str]) -> list[TrainingVisit]:
        """Every planned private training of the athletes in the order of the days, whoever
        coaches it: each takes a training before the ones after it do."""
        ids = list(athlete_ids)
        out: list[tuple[tuple[date, str, str], TrainingVisit]] = []
        for i in range(0, len(ids), 500):
            rows = self.session.execute(
                select(
                    PrivateTraining.held_on,
                    PrivateTraining.starts_at,
                    PrivateTraining.id,
                    PrivateTrainingAthlete.athlete_id,
                )
                .join(PrivateTraining, PrivateTraining.id == PrivateTrainingAthlete.training_id)
                .where(
                    PrivateTraining.club_id == self.ctx.club_id,
                    PrivateTraining.deleted_at.is_(None),
                    PrivateTraining.status == TrainingStatus.PLANNED.value,
                    PrivateTrainingAthlete.deleted_at.is_(None),
                    PrivateTrainingAthlete.takes_part.is_(True),
                    PrivateTrainingAthlete.athlete_id.in_(ids[i : i + 500]),
                )
            )
            out += [((on, at, tid), _visit(tid, a, on)) for on, at, tid, a in rows]
        out.sort(key=lambda pair: pair[0])
        return [visit for _key, visit in out]

    def memberships_on(self) -> bool:
        return ModuleAccess(self.session, self.ctx.club_id).is_enabled(MEMBERSHIP_MODULE)

    def _reads_memberships(self) -> bool:
        access = ModuleAccess(self.session, self.ctx.club_id)
        return (
            access.is_enabled(MEMBERSHIP_MODULE, self.ctx.actor.role)
            and not module_hidden(self.session, self.ctx.actor, MEMBERSHIP_MODULE)
            and self.perms.can_read(MEMBERSHIP)
        )

    # ---- writing ------------------------------------------------------------------------

    def create(self, raw: Mapping[str, Any]) -> PrivateTraining:
        self.perms.require(f"{PRIVATE}.create")
        values, athlete_ids = self._clean(raw, None)
        training = self.repo.add(PrivateTraining(**values))
        self.session.flush()
        self._set_athletes(training, athlete_ids or [])
        self.session.flush()
        return training

    def update(self, training: PrivateTraining, raw: Mapping[str, Any]) -> PrivateTraining:
        """Change the fields that were sent. Setting the status it already has changes
        nothing, so a second "held" is the first one."""
        self.perms.require(f"{PRIVATE}.update")
        values, athlete_ids = self._clean(raw, training)
        self.repo.update(training, values)
        if athlete_ids is not None:
            self._set_athletes(training, athlete_ids)
        self.session.flush()
        return training

    def delete(self, training: PrivateTraining) -> None:
        self.repo.soft_delete(training)

    def restore(self, training: PrivateTraining) -> None:
        """Bring a deleted training back, unless it was entered anew in the meantime."""
        errors: dict[str, str] = {}
        self._check_twice({}, None, training, errors)
        if errors:
            raise ValidationFailed(errors)
        self.repo.restore(training)

    def _set_athletes(self, training: PrivateTraining, athlete_ids: Sequence[str]) -> None:
        rows = {p.athlete_id: p for p in training.participants}
        for athlete_id in athlete_ids:
            if athlete_id not in rows:
                training.participants.append(
                    PrivateTrainingAthlete(club_id=self.ctx.club_id, athlete_id=athlete_id)
                )
        wanted = set(athlete_ids)
        for athlete_id, row in rows.items():
            if row.takes_part != (athlete_id in wanted):
                self.participants.update(row, {"takes_part": athlete_id in wanted})

    def _clean(
        self, raw: Mapping[str, Any], existing: PrivateTraining | None
    ) -> tuple[dict[str, Any], list[str] | None]:
        errors: dict[str, str] = {}
        values: dict[str, Any] = {}

        def asked(name: str) -> bool:
            return existing is None or name in raw

        if asked("coach_user_id"):
            self._clean_coach(raw, existing, values, errors)
        if asked("discipline_id"):
            wanted = str(raw.get("discipline_id") or "")
            if wanted and wanted not in {d.id for d in self.disciplines(existing)}:
                errors["discipline_id"] = "private_training.error.discipline"
            values["discipline_id"] = wanted or None
        if asked("held_on"):
            day = parse_day(raw.get("held_on"))
            if day is None or not in_range(day):
                errors["held_on"] = "private_training.error.date"
            values["held_on"] = day
        if asked("starts_at"):
            values["starts_at"] = parse_time(raw.get("starts_at"))
            if values["starts_at"] is None:
                errors["starts_at"] = "private_training.error.time"
        if asked("duration_min"):
            values["duration_min"] = self._clean_length(raw.get("duration_min"), errors)
        if asked("place"):
            values["place"] = " ".join(str(raw.get("place") or "").split()) or None
            if len(values["place"] or "") > PLACE_MAX:
                errors["place"] = "private_training.error.too_long"
        if asked("note"):
            # A browser sends CRLF and counts one character for a new line.
            values["note"] = str(raw.get("note") or "").replace("\r\n", "\n").strip() or None
            if len(values["note"] or "") > NOTE_MAX:
                errors["note"] = "private_training.error.too_long"
        if asked("status"):
            status = str(raw.get("status") or TrainingStatus.PLANNED.value)
            if status not in STATUSES:
                errors["status"] = "private_training.error.status"
            values["status"] = status
        self._check_held(values, existing, errors)
        athlete_ids = None
        if asked("athlete_ids"):
            athlete_ids = self._clean_athletes(raw.get("athlete_ids"), existing, errors)
        if not errors:
            self._check_twice(values, athlete_ids, existing, errors)
        if errors:
            raise ValidationFailed(errors)
        return values, athlete_ids

    def _check_twice(
        self,
        values: Mapping[str, Any],
        athlete_ids: Sequence[str] | None,
        existing: PrivateTraining | None,
        errors: dict[str, str],
    ) -> None:
        """The coach already has a training at this moment with one of the athletes: a form
        sent twice must not write two trainings off."""

        def value(name: str) -> Any:
            return values[name] if name in values else getattr(existing, name)

        if value("status") == TrainingStatus.CANCELLED.value:
            return
        ids = athlete_ids if athlete_ids is not None else self.live_ids(existing)  # type: ignore[arg-type]
        same = (
            select(PrivateTraining.id)
            .join(PrivateTrainingAthlete, PrivateTrainingAthlete.training_id == PrivateTraining.id)
            .where(
                PrivateTraining.club_id == self.ctx.club_id,
                PrivateTraining.deleted_at.is_(None),
                PrivateTraining.status != TrainingStatus.CANCELLED.value,
                PrivateTraining.coach_user_id == value("coach_user_id"),
                PrivateTraining.held_on == value("held_on"),
                PrivateTraining.starts_at == value("starts_at"),
                PrivateTraining.id != (existing.id if existing is not None else ""),
                PrivateTrainingAthlete.takes_part.is_(True),
                PrivateTrainingAthlete.athlete_id.in_(ids),
            )
        )
        if self.session.scalar(same.limit(1)) is not None:
            errors["starts_at"] = "private_training.error.twice"

    def _check_held(
        self,
        values: Mapping[str, Any],
        existing: PrivateTraining | None,
        errors: dict[str, str],
    ) -> None:
        """A training of a day to come has not been held: it would write off a training
        that did not happen."""
        status = values.get("status", existing.status if existing is not None else None)
        day = values.get("held_on", existing.held_on if existing is not None else None)
        if status == TrainingStatus.HELD.value and day is not None and day > self.ctx.today():
            field_name = "status" if "status" in values else "held_on"
            errors.setdefault(field_name, "private_training.error.held_ahead")

    def _clean_coach(
        self,
        raw: Mapping[str, Any],
        existing: PrivateTraining | None,
        values: dict[str, Any],
        errors: dict[str, str],
    ) -> None:
        wanted = str(raw.get("coach_user_id") or "")
        if not wanted:
            if existing is None and raw.get("coach_user_id") is None:
                wanted = self.ctx.actor.user_id or ""
            elif existing is not None and self.coach_hidden(existing):
                return  # the form could not name the coach: the training keeps the coach
        if existing is not None and wanted == existing.coach_user_id:
            return
        if wanted not in {u.id for u in self.coaches(existing)}:
            errors["coach_user_id"] = "private_training.error.coach"
        values["coach_user_id"] = wanted

    @staticmethod
    def _clean_length(raw: Any, errors: dict[str, str]) -> int:
        if raw in (None, ""):
            return DEFAULT_LENGTH
        try:
            length = int(str(raw).strip())
        except ValueError:
            length = 0
        if not MIN_LENGTH <= length <= MAX_LENGTH:
            errors["duration_min"] = "private_training.error.duration"
        return length

    def _clean_athletes(
        self, raw: Any, existing: PrivateTraining | None, errors: dict[str, str]
    ) -> list[str]:
        """The athletes to take part. Those the viewer may not see were not offered, so
        they stay on the training."""
        wanted = list(dict.fromkeys(str(x) for x in (raw or []) if x))
        choosable = {a.id for a in self.athletes(existing)}
        if any(a not in choosable for a in wanted):
            errors["athlete_ids"] = "private_training.error.athlete"
        kept = [
            a
            for a in (self.live_ids(existing) if existing is not None else [])
            if a not in choosable
        ]
        if not wanted and not kept:
            errors["athlete_ids"] = "private_training.error.no_athletes"
        elif len(wanted) + len(kept) > ATHLETES_MAX:
            errors["athlete_ids"] = "private_training.error.too_many"
        return [*kept, *wanted]


def reads_private(session: Session, ctx: ClubContext) -> bool:
    """The person may read private trainings and the module is on for them."""
    return (
        PermissionService(session, ctx.actor).can_read(PRIVATE)
        and ModuleAccess(session, ctx.club_id).is_enabled(PRIVATE, ctx.actor.role)
        and not module_hidden(session, ctx.actor, PRIVATE)
    )


def gives_private(session: Session, ctx: ClubContext) -> bool:
    """The person reads private trainings and has ever had one of their own. The right
    alone says little: every coach has it from the start."""
    if not reads_private(session, ctx) or not ctx.actor.user_id:
        return False
    own = (
        PrivateTrainingRepository(session, ctx)
        .query(include_deleted=False)
        .where(PrivateTraining.coach_user_id == ctx.actor.user_id)
        .with_only_columns(PrivateTraining.id)
        .limit(1)
    )
    return session.scalar(own) is not None


def day_trainings(session: Session, ctx: ClubContext, day: date) -> list[DayTraining]:
    """``training.day``: the signed-in person's own private trainings."""
    return [
        DayTraining(
            key=f"{PRIVATE}:{r.training.id}",
            time=r.training.starts_at,
            end=r.ends_at,
            label_key="entity.private_training",
            href=f"{PATH}/{r.training.id}",
            status=r.training.status,
            status_key=f"private_training.status.{r.training.status}",
            tone=STATUS_TONE.get(r.training.status, "muted"),
            athletes=tuple(p.athlete for p in r.participants),
            others=r.hidden + r.deleted,
            note=" · ".join(x for x in (r.discipline, r.training.place or "") if x),
            off=r.training.status == TrainingStatus.CANCELLED.value,
        )
        for r in coach_trainings(session, ctx, ctx.actor.user_id or "", day)
    ]


def coach_trainings(
    session: Session, ctx: ClubContext, coach_user_id: str, day: date
) -> list[TrainingRow]:
    """For the coach's page «Сьогодні»: the private trainings of ``coach_user_id`` on
    ``day``, in the order of the day (the cancelled ones too). Empty when the viewer may
    not read private trainings, asks for another coach without being an administrator, or
    the module is off for the club or the viewer."""
    if not reads_private(session, ctx):
        return []
    perms = PermissionService(session, ctx.actor)
    return PrivateTrainingService(session, ctx, perms).of_day(day, coach_user_id)


def home_today(session: Session, ctx: ClubContext) -> list[tuple[str, str | None]]:
    """The signed-in person's own private trainings of today on the home page."""
    rows = coach_trainings(session, ctx, ctx.actor.user_id or "", ctx.today())
    return [
        (f"{r.training.starts_at} {names(r)}".rstrip(), f"{PATH}/{r.training.id}")
        for r in rows
        if r.training.status != TrainingStatus.CANCELLED.value
    ]


def names(row: TrainingRow, limit: int = 2) -> str:
    """The athletes in a line: at most ``limit`` names, then "+N"."""
    shown = [p.athlete.full_name for p in row.participants[:limit]]
    rest = len(row.participants) + row.hidden + row.deleted - len(shown)
    return ", ".join(shown) + (f" +{rest}" if rest else "")
