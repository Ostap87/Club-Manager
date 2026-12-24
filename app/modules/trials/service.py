"""Trial sessions: what the staff write down and change, who is a newcomer, the
statistics of a period and the conversion into memberships.

Conversion is never stored as a number: it is counted from the trials and the
memberships every time. The status ``converted`` follows the data: whenever trials are
read (and by an hourly job) a trial whose athlete bought a membership on the day of the
first contact or later gets it.
"""

from __future__ import annotations

import logging
import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

from sqlalchemy import ColumnElement, Select, and_, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.audit.service import bind_actor, record
from app.core.config import get_settings
from app.core.context import SYSTEM, Actor, ClubContext
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.events.bus import DomainEvent, bus
from app.core.i18n import Translator
from app.core.jobs import partly_failed
from app.core.models import Club
from app.core.modules.registry import ModuleAccess
from app.core.names import sort_key
from app.core.options import ClubOptions
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.storage import current_storage
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.domain import normalize_email, normalize_phone
from app.modules.athletes.extensions import AthleteFlag, HeaderBadge, TrainingRef
from app.modules.athletes.models import Athlete, AthleteStatus, MemberClub
from app.modules.athletes.queries import coach_scope, search
from app.modules.athletes.service import AthleteService, MemberClubService
from app.modules.groups.models import TrainingGroup
from app.modules.groups.service import GROUP, GroupService, parse_hhmm
from app.modules.trials import memberships
from app.modules.trials.models import SIMILAR_KEY, Trial, TrialSource, TrialStatus
from app.modules.trials.options import NEWCOMER_DAYS, PRICE

TRIAL = "trial"  # permission resource: trial.read / .create / .update
MODULE = "trials"
log = logging.getLogger(__name__)

# The statuses a person sets; ``converted`` follows the memberships.
MANUAL_STATUSES = (
    TrialStatus.REQUESTED.value,
    TrialStatus.SCHEDULED.value,
    TrialStatus.ATTENDED.value,
    TrialStatus.NO_SHOW.value,
    TrialStatus.DECLINED.value,
)
STATUSES = tuple(s.value for s in TrialStatus)
# Trials that happened: the person came (and may have bought a membership since).
HELD = (TrialStatus.ATTENDED.value, TrialStatus.CONVERTED.value)
# Closed by a person with an answer of the person's own: the program does not turn it
# into a purchase afterwards.
CLOSED_BY_HAND = (TrialStatus.NO_SHOW.value, TrialStatus.DECLINED.value)
STATUS_TONE = {
    TrialStatus.REQUESTED.value: "accent",
    TrialStatus.SCHEDULED.value: "warning",
    TrialStatus.ATTENDED.value: "success",
    TrialStatus.NO_SHOW.value: "danger",
    TrialStatus.CONVERTED.value: "success",
    TrialStatus.DECLINED.value: "muted",
}

NOTE_MAX = 1000
NAME_MAX = 100
PARENT_NAME_MAX = 200
EMAIL_MAX = 254
# How far ahead a trial may be set.
AHEAD_DAYS = 366
# The statistics of the trials page: the period the page opens with.
DEFAULT_PERIOD_DAYS = 30
MAX_PERIOD_DAYS = 3 * 366


# ---- events -------------------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class TrialRequested(DomainEvent):
    """A trial was asked for: through the public form (``source = public_form``) or
    written down by the staff."""

    trial_id: str
    athlete_id: str
    member_club_id: str | None
    source: str
    # The request was attached to an athlete who already was in the club.
    possible_duplicate: bool = False


@dataclass(frozen=True, kw_only=True)
class TrialStatusChanged(DomainEvent):
    trial_id: str
    athlete_id: str
    old_status: str
    new_status: str


# ---- repositories -------------------------------------------------------------------------


class TrialRepository(TenantRepository[Trial]):
    model = Trial


def _back(day: date, days: int) -> date:
    """``days`` before ``day``; the first date there is, for a typed "0001-01-01"."""
    return day - timedelta(days=days) if (day - date.min).days >= days else date.min


@dataclass
class TrialFilter:
    date_from: date
    date_to: date
    member_club_id: str = ""
    status: str = ""
    # Only the first trials of the period's newcomers (the "newcomers" of ``stats``).
    newcomers: bool = False
    # The filters of the page only.
    group_id: str = ""
    source: str = ""
    q: str = ""  # a name, and by right a phone or a birth date

    @classmethod
    def parse(cls, params: Mapping[str, str], today: date) -> TrialFilter:
        def day(key: str, default: date) -> date:
            try:
                return date.fromisoformat(params.get(key, "").strip()[:10])
            except ValueError:
                return default

        to = day("to", today)
        start = day("from", _back(to, DEFAULT_PERIOD_DAYS - 1))
        if start > to:
            start, to = to, start
        start = max(start, _back(to, MAX_PERIOD_DAYS))
        status = params.get("status", "")
        return cls(
            date_from=start,
            date_to=to,
            member_club_id=params.get("member_club", "").strip()[:26],
            status=status if status in STATUSES else "",
            newcomers=params.get("newcomers", "").strip().lower() in ("1", "true", "on"),
        )


@dataclass
class TrialRow:
    trial: Trial
    athlete: Athlete
    # The viewer may open the athlete's page (a coach of the member club the form
    # belongs to sees a request of an athlete filed under another member club).
    athlete_visible: bool
    # Whom a request of the public form resembles, and whether the viewer may open them.
    similar_id: str = ""
    similar_visible: bool = False
    newcomer: bool = False
    group_name: str = ""
    member_club_name: str = ""


@dataclass
class Stats:
    requests: int = 0
    newcomers: int = 0
    held: int = 0
    no_shows: int = 0
    converted: int = 0
    # Days from the first contact to the purchase, of every converted newcomer.
    days: list[int] = field(default_factory=list)
    # False: memberships are off (or not installed), so nothing is said about them.
    conversion_known: bool = True

    @property
    def rate(self) -> float:
        return round(100 * self.converted / self.newcomers, 1) if self.newcomers else 0.0

    @property
    def median_days(self) -> float | None:
        return float(statistics.median(self.days)) if self.days else None


def first_contacts(session: Session, club_id: str, athlete_ids: Iterable[str]) -> dict[str, date]:
    """The earliest first contact of each athlete over all the athlete's trials."""
    ids = list(dict.fromkeys(athlete_ids))
    out: dict[str, date] = {}
    for i in range(0, len(ids), 500):
        rows = session.execute(
            select(Trial.athlete_id, func.min(Trial.first_contact_on))
            .where(
                Trial.club_id == club_id,
                Trial.deleted_at.is_(None),
                Trial.athlete_id.in_(ids[i : i + 500]),
            )
            .group_by(Trial.athlete_id)
        )
        out.update({a: d for a, d in rows})
    return out


def newcomers(session: Session, club_id: str, athlete_ids: Iterable[str], today: date) -> set[str]:
    """A newcomer: the first trial is within the last N days (club option) and the
    athlete has no membership yet."""
    days = int(ClubOptions(session, club_id).get(NEWCOMER_DAYS))
    try:
        since = today - timedelta(days=days)
    except OverflowError:  # a day at the very start of the calendar: everybody is later
        since = date.min
    firsts = {a: d for a, d in first_contacts(session, club_id, athlete_ids).items() if d >= since}
    if not firsts:
        return set()
    bought = memberships.start_days(session, club_id, firsts)
    return {a for a in firsts if not bought.get(a)}


def sync_conversions(session: Session, club_id: str) -> int:
    """Give ``converted`` to the trials whose athlete bought a membership on the day of
    the athlete's first contact or later (trials taken after that purchase are not the
    reason for it and keep their status). A trial a person closed as "did not come" or
    "said no" keeps what that person wrote: the membership came some other way. Returns
    how many trials changed; the caller commits.

    The program makes this change, not whoever opened the page: the audit log and
    ``TrialStatusChanged`` name no user. Each trial is claimed by a conditional update
    (its status still the one read), so two requests at the same time change it, log it
    and announce it once."""
    if not memberships.available(session, club_id):
        return 0
    open_trials = list(
        session.scalars(
            select(Trial).where(
                Trial.club_id == club_id,
                Trial.deleted_at.is_(None),
                Trial.status.not_in((TrialStatus.CONVERTED.value, *CLOSED_BY_HAND)),
            )
        )
    )
    if not open_trials:
        return 0
    athlete_ids = {t.athlete_id for t in open_trials}
    firsts = first_contacts(session, club_id, athlete_ids)
    starts = memberships.start_days(session, club_id, athlete_ids)
    due: list[Trial] = []
    for t in open_trials:
        first = firsts.get(t.athlete_id)
        bought = memberships.bought_after(starts.get(t.athlete_id, []), first) if first else None
        if bought is not None and t.first_contact_on <= bought:
            due.append(t)
    if not due:
        return 0
    new = TrialStatus.CONVERTED.value
    program = Actor(user_id=None, display_name=SYSTEM.display_name, club_id=club_id, role=None)
    before = session.info.get("actor")
    bind_actor(session, program)
    changed = 0
    try:
        for t in due:
            old = t.status
            claimed = session.execute(
                update(Trial)
                .where(Trial.id == t.id, Trial.status == old, Trial.deleted_at.is_(None))
                .values(status=new, updated_at=utcnow(), updated_by=None)
                .execution_options(synchronize_session=False)
            )
            session.expire(t)
            if getattr(claimed, "rowcount", 0) != 1:
                continue  # another request has just changed it
            changed += 1
            record(
                session,
                "update",
                Trial.__tablename__,
                t.id,
                changes={"status": [old, new]},
                club_id=club_id,
            )
            bus.publish(
                session,
                TrialStatusChanged(
                    club_id=club_id,
                    actor_id=None,
                    trial_id=t.id,
                    athlete_id=t.athlete_id,
                    old_status=old,
                    new_status=new,
                ),
            )
        if changed:
            session.flush()
    finally:
        if before is None:
            session.info.pop("actor", None)
        else:
            bind_actor(session, before)
    return changed


def hourly_sync(session: Session) -> None:
    """The scheduled job: conversions of every club where the module is on, each club in
    its own transaction (one club's failure does not undo the others')."""
    club_ids = list(session.scalars(select(Club.id)))
    for club_id in club_ids:
        try:
            if ModuleAccess(session, club_id).is_enabled(MODULE):
                sync_conversions(session, club_id)
            session.commit()
        except Exception as e:
            session.rollback()
            log.exception("trials: conversions of club %s failed", club_id)
            partly_failed(e)


# ---- the staff ----------------------------------------------------------------------------


@dataclass
class GroupChoice:
    group: TrainingGroup
    times: list[tuple[tuple[int, ...], str, str]]


class TrialService:
    def __init__(
        self, session: Session, ctx: ClubContext, perms: PermissionService | None = None
    ) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms or PermissionService(session, ctx.actor)
        self.repo = TrialRepository(session, ctx)

    # ---- reading ------------------------------------------------------------------------

    def _query(self) -> Select[Trial, Athlete]:
        stmt = (
            select(Trial, Athlete)
            .join(Athlete, Athlete.id == Trial.athlete_id)
            .where(
                Trial.club_id == self.ctx.club_id,
                Trial.deleted_at.is_(None),
                Athlete.deleted_at.is_(None),
            )
        )
        cond = self._scope()
        return stmt if cond is None else stmt.where(cond)

    def _scope(self) -> ColumnElement[bool] | None:
        athletes = coach_scope(self.ctx)
        if athletes is None:
            return None
        assigned = MemberClubService(self.session, self.ctx).coach_clubs(self.ctx.actor.user_id)
        if not assigned:
            return athletes
        return or_(athletes, Trial.member_club_id.in_(assigned))

    def _visible_athletes(self, ids: Iterable[str]) -> set[str]:
        ids = list(dict.fromkeys(ids))
        cond = coach_scope(self.ctx)
        if cond is None:
            return set(ids)
        out: set[str] = set()
        for i in range(0, len(ids), 500):
            out |= set(
                self.session.scalars(
                    select(Athlete.id).where(Athlete.id.in_(ids[i : i + 500]), cond)
                )
            )
        return out

    def _deleted(self, ids: Iterable[str]) -> set[str]:
        """Those of ``ids`` who are deleted: only an administrator opens them."""
        wanted = sorted({i for i in ids if i})
        out: set[str] = set()
        for i in range(0, len(wanted), 500):
            out |= set(
                self.session.scalars(
                    select(Athlete.id).where(
                        Athlete.id.in_(wanted[i : i + 500]), Athlete.deleted_at.is_not(None)
                    )
                )
            )
        return out

    def filter_groups(self) -> list[tuple[str, str]]:
        """The groups of the trials the viewer sees, id and name: a choice of the filter."""
        used = self._query().with_only_columns(Trial.group_id)
        stmt = select(TrainingGroup.id, TrainingGroup.name).where(
            TrainingGroup.club_id == self.ctx.club_id, TrainingGroup.id.in_(used)
        )
        found = [(i, name) for i, name in self.session.execute(stmt)]
        return sorted(found, key=lambda g: (sort_key(g[1]), g[0]))

    def _found(self, q: str) -> ColumnElement[bool]:
        """Whose name matches. By a phone, an e-mail or a birth date only the athletes the
        viewer may open are found, and only with the right to read those."""
        names = search(q)
        contacts = self.perms.can_read("athlete.contacts")
        births = self.perms.can_read("athlete.core")
        if not contacts and not births:
            return names
        more = search(q, contacts=contacts, births=births)
        own = coach_scope(self.ctx)
        return or_(names, more if own is None else and_(own, more))

    def rows(self, f: TrialFilter) -> list[TrialRow]:
        """The trials of the filter, the latest first."""
        return self.of_ids(self.ids(f))

    def of_ids(self, ids: Sequence[str]) -> list[TrialRow]:
        """The rows of these trials, in this order."""
        found: dict[str, tuple[Trial, Athlete]] = {}
        for i in range(0, len(ids), 500):
            stmt = self._query().where(Trial.id.in_(ids[i : i + 500]))
            found.update((t.id, (t, a)) for t, a in self.session.execute(stmt))
        return self._rows([found[i] for i in ids if i in found])

    def ids(self, f: TrialFilter) -> list[str]:
        self.perms.require(f"{TRIAL}.read")
        stmt = self._query().where(
            or_(
                Trial.first_contact_on.between(f.date_from, f.date_to),
                Trial.trial_date.between(f.date_from, f.date_to),
            )
        )
        if f.member_club_id:
            stmt = stmt.where(Trial.member_club_id == f.member_club_id)
        if f.status:
            stmt = stmt.where(Trial.status == f.status)
        if f.group_id:
            stmt = stmt.where(Trial.group_id == f.group_id)
        if f.source:
            stmt = stmt.where(Trial.source == f.source)
        stmt = stmt.order_by(
            func.coalesce(Trial.trial_date, Trial.first_contact_on).desc(),
            Trial.trial_time.desc().nulls_last(),
            Trial.created_at.desc(),
            Trial.id,
        )
        if f.q:
            stmt = stmt.where(self._found(f.q))
        light = stmt.with_only_columns(Trial.id, Trial.athlete_id, Trial.first_contact_on)
        rows = self.session.execute(light).all()
        if f.newcomers:
            fresh, _starts = self._period_newcomers({a for _t, a, _d in rows}, f)
            # One row a newcomer: the trial of the first contact; of two on that day, the
            # one entered first (the list runs newest first).
            kept: dict[str, str] = {}
            for trial_id, athlete_id, day in reversed(rows):
                if fresh.get(athlete_id) == day and athlete_id not in kept:
                    kept[athlete_id] = trial_id
            rows = [r for r in rows if kept.get(r[1]) == r[0]]
        return [r[0] for r in rows]

    def _period_newcomers(
        self, athlete_ids: Iterable[str], f: TrialFilter
    ) -> tuple[dict[str, date], dict[str, list[date]]]:
        """The newcomers of the period among ``athlete_ids`` with their first contact (the
        first contact ever is in the period and no membership started before it), and
        the start days of their memberships."""
        firsts = first_contacts(self.session, self.ctx.club_id, athlete_ids)
        in_range = [a for a, d in firsts.items() if f.date_from <= d <= f.date_to]
        starts = memberships.start_days(self.session, self.ctx.club_id, in_range)
        fresh = {
            a: firsts[a] for a in in_range if not any(d < firsts[a] for d in starts.get(a, []))
        }
        return fresh, starts

    def _rows(self, pairs: list[tuple[Trial, Athlete]]) -> list[TrialRow]:
        athlete_ids = [a.id for _t, a in pairs]
        similar = {t.id: str((t.request_data or {}).get(SIMILAR_KEY) or "") for t, _a in pairs}
        visible = self._visible_athletes([*athlete_ids, *filter(None, similar.values())])
        if not self.ctx.actor.is_admin:
            visible -= self._deleted(similar.values())
        fresh = newcomers(self.session, self.ctx.club_id, athlete_ids, self.ctx.today())
        groups = {
            g.id: g.name
            for g in self.session.scalars(
                select(TrainingGroup).where(
                    TrainingGroup.club_id == self.ctx.club_id,
                    TrainingGroup.id.in_({t.group_id for t, _a in pairs if t.group_id}),
                )
            )
        }
        clubs = {c.id: c.name for c in MemberClubService(self.session, self.ctx).list()}
        return [
            TrialRow(
                trial=t,
                athlete=a,
                athlete_visible=a.id in visible,
                similar_id=similar[t.id],
                similar_visible=similar[t.id] in visible,
                newcomer=a.id in fresh,
                group_name=groups.get(t.group_id or "", ""),
                member_club_name=clubs.get(t.member_club_id or "", ""),
            )
            for t, a in pairs
        ]

    def get(self, trial_id: str) -> Trial:
        self.perms.require(f"{TRIAL}.read")
        found = self.session.execute(self._query().where(Trial.id == trial_id)).first()
        if found is None:
            raise NotFound(f"Trial {trial_id}")
        trial: Trial = found[0]
        return trial

    def row(self, trial_id: str) -> TrialRow:
        trial = self.get(trial_id)
        athlete = self.session.get(Athlete, trial.athlete_id)
        assert athlete is not None
        return self._rows([(trial, athlete)])[0]

    def stats(self, f: TrialFilter) -> Stats:
        """The numbers of the period ``f`` (inclusive), within what the viewer sees:

        - requests: trials whose first contact is in the period;
        - newcomers: athletes whose first contact ever is in the period and who had no
          membership that started before it (the rule of the newcomer badge: somebody
          who was already a member is not a newcomer);
        - held / no-shows: trials of the period (by their day) that took place / that
          the person missed;
        - converted: of those newcomers, the ones who bought a membership on the day of
          the first contact or later, and how many days that took.
        """
        self.perms.require(f"{TRIAL}.read")
        base = self._query()
        if f.member_club_id:
            base = base.where(Trial.member_club_id == f.member_club_id)
        pairs = [(t, a) for t, a in self.session.execute(base)]
        out = Stats(conversion_known=memberships.available(self.session, self.ctx.club_id))

        def in_period(d: date | None) -> bool:
            return d is not None and f.date_from <= d <= f.date_to

        for t, _a in pairs:
            if in_period(t.first_contact_on):
                out.requests += 1
            day = t.trial_date or t.first_contact_on
            if in_period(day) and t.status in HELD:
                out.held += 1
            if in_period(day) and t.status == TrialStatus.NO_SHOW.value:
                out.no_shows += 1
        fresh, starts = self._period_newcomers({a.id for _t, a in pairs}, f)
        out.newcomers = len(fresh)
        for athlete_id, first in fresh.items():
            bought = memberships.bought_after(starts.get(athlete_id, []), first)
            if bought is not None:
                out.converted += 1
                out.days.append((bought - first).days)
        return out

    def requested_count(self) -> int:
        """Requests nobody has taken up yet: the number next to the menu entry."""
        if not self.perms.can_read(TRIAL):
            return 0
        stmt = self._query().where(Trial.status == TrialStatus.REQUESTED.value)
        return int(self.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)

    # ---- choices of the forms -----------------------------------------------------------

    def member_clubs(self) -> Sequence[MemberClub]:
        return MemberClubService(self.session, self.ctx).visible()

    def groups(self) -> list[GroupChoice]:
        """Active groups the viewer may see, with their times (the groups module on)."""
        access = ModuleAccess(self.session, self.ctx.club_id)
        if not access.is_enabled("groups", self.ctx.actor.role) or not self.perms.can_read(GROUP):
            return []
        svc = GroupService(self.session, self.ctx, self.perms)
        return _with_times(svc, svc.groups(), self.ctx.today())

    def athletes(self, chosen: str = "") -> list[Athlete]:
        """Athletes the viewer may add a trial for: visible and not left, and the one
        already ``chosen`` (the warning about a possible duplicate offers a former one)."""
        stmt = (
            select(Athlete)
            .where(
                Athlete.club_id == self.ctx.club_id,
                Athlete.deleted_at.is_(None),
                or_(Athlete.status != AthleteStatus.LEFT.value, Athlete.id == chosen),
            )
            .order_by(Athlete.sort_name)
        )
        cond = coach_scope(self.ctx)
        if cond is not None:
            stmt = stmt.where(cond)
        return list(self.session.scalars(stmt))

    # ---- writing ------------------------------------------------------------------------

    def create(self, raw: Mapping[str, Any], *, confirm_duplicate: bool | str = False) -> Trial:
        """A trial for an athlete of the club (``athlete_id``) or for a new person (the
        names, the birth date and the contacts; the athlete is created by the athletes
        module with the viewer's own rights there, and its warning about a possible
        duplicate, which ``confirm_duplicate`` answers)."""
        self.perms.require(f"{TRIAL}.create")
        today = self.ctx.today()
        errors: dict[str, str] = {}
        values = self._clean_trial(raw, errors, today)
        athlete_id = str(raw.get("athlete_id") or "").strip()
        athlete: Athlete | None = None
        person: dict[str, Any] = {}
        if athlete_id:
            athlete = self.session.scalar(
                select(Athlete).where(
                    Athlete.id == athlete_id,
                    Athlete.club_id == self.ctx.club_id,
                    Athlete.deleted_at.is_(None),
                    *([c] if (c := coach_scope(self.ctx)) is not None else []),
                )
            )
            if athlete is None:
                errors["athlete_id"] = "trials.error.athlete"
        else:
            person = self._clean_person(raw, errors)
        if errors:
            raise ValidationFailed(errors)
        group = values.pop("group")
        if athlete is None:
            athlete = self._new_athlete(person, group, confirm_duplicate)
        member_club_id = group.member_club_id if group is not None else athlete.member_club_id
        trial = Trial(
            athlete_id=athlete.id,
            member_club_id=member_club_id,
            group_id=group.id if group is not None else None,
            source=TrialSource.STAFF.value,
            status=(
                TrialStatus.SCHEDULED.value if values["trial_date"] else TrialStatus.REQUESTED.value
            ),
            price=Decimal(int(ClubOptions(self.session, self.ctx.club_id).get(PRICE))),
            currency=get_settings().currency,
            **values,
        )
        self.repo.add(trial)
        self.session.flush()
        bus.publish(
            self.session,
            TrialRequested(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                trial_id=trial.id,
                athlete_id=athlete.id,
                member_club_id=member_club_id,
                source=trial.source,
            ),
        )
        sync_conversions(self.session, self.ctx.club_id)
        return trial

    def update(self, trial: Trial, raw: Mapping[str, Any]) -> Trial:
        """Change the status (``converted`` is the program's), the day, the time, the
        group or the note. Only the fields given are changed."""
        self.perms.require(f"{TRIAL}.update")
        errors: dict[str, str] = {}
        changes: dict[str, Any] = {}
        if "status" in raw:
            status = str(raw.get("status") or "")
            if status not in MANUAL_STATUSES:
                errors["status"] = "trials.error.status"
            changes["status"] = status
        if any(k in raw for k in ("trial_date", "trial_time", "group_id", "note")):
            values = self._clean_trial(
                {
                    "trial_date": raw.get("trial_date", trial.trial_date),
                    "trial_time": raw.get("trial_time", trial.trial_time),
                    "group_id": raw.get("group_id", trial.group_id),
                    "note": raw.get("note", trial.note),
                    "first_contact_on": trial.first_contact_on,
                },
                errors,
                self.ctx.today(),
                keep_group=trial.group_id,
            )
            group = values.pop("group")
            values.pop("first_contact_on")
            changes.update(values)
            changes["group_id"] = group.id if group is not None else None
            if group is not None:
                changes["member_club_id"] = group.member_club_id
        if errors:
            raise ValidationFailed(errors)
        old = trial.status
        self.repo.update(trial, changes)
        self.session.flush()
        if trial.status != old:
            bus.publish(
                self.session,
                TrialStatusChanged(
                    club_id=self.ctx.club_id,
                    actor_id=self.ctx.actor.user_id,
                    trial_id=trial.id,
                    athlete_id=trial.athlete_id,
                    old_status=old,
                    new_status=trial.status,
                ),
            )
        return trial

    def delete(self, trial: Trial) -> None:
        self.repo.soft_delete(trial)

    # ---- cleaning -----------------------------------------------------------------------

    def _clean_trial(
        self,
        raw: Mapping[str, Any],
        errors: dict[str, str],
        today: date,
        *,
        keep_group: str | None = None,
    ) -> dict[str, Any]:
        out: dict[str, Any] = {}
        out["trial_date"] = _day(raw.get("trial_date"), errors, "trial_date")
        if out["trial_date"] and out["trial_date"] > today + timedelta(days=AHEAD_DAYS):
            errors["trial_date"] = "trials.error.date_far"
        time_raw = str(raw.get("trial_time") or "").strip()
        out["trial_time"] = parse_hhmm(time_raw) if time_raw else None
        if time_raw and out["trial_time"] is None:
            errors["trial_time"] = "trials.error.time"
        first = _day(raw.get("first_contact_on"), errors, "first_contact_on") or today
        if first > today:
            errors["first_contact_on"] = "trials.error.future"
        out["first_contact_on"] = first
        note = str(raw.get("note") or "").strip()
        if len(note) > NOTE_MAX:
            errors["note"] = "trials.error.too_long"
        out["note"] = note or None
        group_id = str(raw.get("group_id") or "").strip()
        out["group"] = None
        if group_id:
            choices = {c.group.id: c.group for c in self.groups()}
            group = choices.get(group_id)
            if group is None and group_id == keep_group:
                group = self.session.get(TrainingGroup, group_id)
            if group is None:
                errors["group_id"] = "trials.error.group"
            out["group"] = group
        return out

    def _clean_person(self, raw: Mapping[str, Any], errors: dict[str, str]) -> dict[str, Any]:
        person = clean_person(raw, errors, self.ctx.today(), require_phone=False)
        member_club = str(raw.get("member_club_id") or "").strip()
        if member_club:
            person["member_club"] = member_club
        return person

    def _new_athlete(
        self, person: dict[str, Any], group: TrainingGroup | None, confirm_duplicate: bool | str
    ) -> Athlete:
        raw = dict(person)
        if group is not None:
            raw["member_club"] = group.member_club_id
            if group.discipline_id:
                raw["disciplines"] = [group.discipline_id]
        svc = AthleteService(self.session, self.ctx, self.perms, current_storage())
        result = svc.save(None, raw, confirm_duplicate=confirm_duplicate)
        if result.athlete is None:
            # The viewer may only propose athletes: a trial needs one that exists.
            raise PermissionDenied("athlete.core.create")
        return result.athlete


# ---- the person: shared by the staff form and the public form ----------------------------


def _day(raw: Any, errors: dict[str, str], key: str) -> date | None:
    if raw in (None, ""):
        return None
    if isinstance(raw, date):
        return raw
    try:
        return date.fromisoformat(str(raw).strip()[:10])
    except ValueError:
        errors[key] = "trials.error.date"
        return None


def _text(raw: Mapping[str, Any], key: str) -> str:
    return " ".join(str(raw.get(key) or "").split())


def clean_person(
    raw: Mapping[str, Any], errors: dict[str, str], today: date, *, require_phone: bool
) -> dict[str, Any]:
    """The names, the birth date and the contacts of a new person, as canonical values
    of the athletes module. A minor needs the parent's name and phone."""
    from app.modules.athletes.domain import is_minor

    out: dict[str, Any] = {}
    for key in ("first_name", "last_name"):
        value = _text(raw, key)
        if not value:
            errors[key] = "trials.error.required"
        elif len(value) > NAME_MAX:
            errors[key] = "trials.error.too_long"
        out[key] = value
    birth = _day(raw.get("birth_date"), errors, "birth_date")
    if birth is None and "birth_date" not in errors:
        errors["birth_date"] = "trials.error.required"
    elif birth is not None and (birth > today or birth.year < today.year - 100):
        errors["birth_date"] = "trials.error.birth_date"
    out["birth_date"] = birth.isoformat() if birth else None
    for key, required in (("phone", require_phone), ("parent_phone", False)):
        value = str(raw.get(key) or "").strip()
        if len(value) > 32:
            errors[key] = "trials.error.phone"
            continue
        try:
            out[key] = normalize_phone(value)
        except ValueError:
            errors[key] = "trials.error.phone"
            continue
        if required and not out[key]:
            errors[key] = "trials.error.required"
    email = str(raw.get("email") or "").strip()
    try:
        out["email"] = normalize_email(email) if len(email) <= EMAIL_MAX else None
        if len(email) > EMAIL_MAX:
            errors["email"] = "trials.error.email"
    except ValueError:
        errors["email"] = "trials.error.email"
    parent = _text(raw, "parent_name")
    if len(parent) > PARENT_NAME_MAX:
        errors["parent_name"] = "trials.error.too_long"
    out["parent_name"] = parent or None
    if birth is not None and is_minor(birth, today):
        if not out["parent_name"] and "parent_name" not in errors:
            errors["parent_name"] = "trials.error.parent_required"
        if not out.get("parent_phone") and "parent_phone" not in errors:
            errors["parent_phone"] = "trials.error.parent_required"
    # The athletes module's names of the fields.
    return {
        "first_name": out["first_name"],
        "last_name": out["last_name"],
        "birth_date": out["birth_date"],
        "phone": out.get("phone"),
        "email": out.get("email"),
        "emergency_name": out["parent_name"],
        "emergency_phone": out.get("parent_phone"),
    }


def _with_times(svc: GroupService, groups: list[TrainingGroup], today: date) -> list[GroupChoice]:
    from app.modules.groups.service import slot_summary

    slots = svc.slots(groups, today)
    return [GroupChoice(g, slot_summary(s for s in slots if s.group_id == g.id)) for g in groups]


def group_choices_of(
    session: Session, ctx: ClubContext, member_club_id: str | None
) -> list[GroupChoice]:
    """The active groups of one member club (all of the club for ``None``) with their
    times, read for somebody who is not signed in: the public form."""
    stmt = select(TrainingGroup).where(
        TrainingGroup.club_id == ctx.club_id,
        TrainingGroup.deleted_at.is_(None),
        TrainingGroup.is_active.is_(True),
    )
    if member_club_id:
        stmt = stmt.where(TrainingGroup.member_club_id == member_club_id)
    groups = list(session.scalars(stmt.order_by(TrainingGroup.name)))
    svc = GroupService(session, ctx, PermissionService(session, ctx.actor))
    return _with_times(svc, groups, ctx.today())


# ---- contributions to the athletes module -----------------------------------------------


def header_badges(session: Session, ctx: ClubContext, athlete: Athlete) -> list[HeaderBadge]:
    from app.core.i18n import get_translator

    if athlete.id not in newcomers(session, ctx.club_id, [athlete.id], ctx.today()):
        return []
    t = get_translator(get_settings().default_locale)
    return [
        HeaderBadge(
            t.gettext("trials.newcomer"), "emerald", title=t.gettext("trials.newcomer_hint")
        )
    ]


def list_flags(
    session: Session, ctx: ClubContext, athlete_ids: list[str], t: Translator, day: date
) -> dict[str, list[AthleteFlag]]:
    flag = AthleteFlag(t.gettext("trials.newcomer"), "emerald", t.gettext("trials.newcomer_hint"))
    return {a: [flag] for a in newcomers(session, ctx.club_id, athlete_ids, day)}


def training_href(training: TrainingRef) -> str | None:
    """``training.action``: a new trial at this training of a group."""
    key, _, group_id = training.source.partition(":")
    if key != "group" or not group_id or training.off:
        return None
    query = {"group": group_id, "day": training.day.isoformat(), "time": training.time}
    return f"/trials/new?{urlencode(query)}"


def nav_count(session: Session, ctx: ClubContext) -> int:
    return TrialService(session, ctx).requested_count()


__all__ = [
    "MANUAL_STATUSES",
    "STATUSES",
    "STATUS_TONE",
    "TRIAL",
    "Stats",
    "TrialFilter",
    "TrialRequested",
    "TrialRow",
    "TrialService",
    "TrialStatusChanged",
    "clean_person",
    "group_choices_of",
    "header_badges",
    "hourly_sync",
    "list_flags",
    "nav_count",
    "newcomers",
    "sync_conversions",
    "training_href",
]
