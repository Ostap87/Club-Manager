"""Trainings counted against a membership.

A membership may be for a number of trainings (``Membership.sessions_total``). How many
of them are used is **never stored**: it is counted from the attendance marks every time
it is shown, so a corrected or removed mark, a deleted or restored training and a changed
term show up at once, and a training cannot be charged twice.

The rules:

* One training is used by every "present" mark of the athlete on a training that is not
  deleted and whose date is inside the membership's term (both days included) and not
  inside one of its freeze periods, plus ``sessions_before``: the trainings used before
  the club started to count them here.
* The term is the one the freeze periods make: it ends as many days after the entered
  end date as were frozen. A training on a frozen day is not charged to the frozen
  membership at all, not even as one over its limit: another membership of the athlete
  valid on that day takes it, or nobody does. The mark itself is never refused.
* Two memberships of one athlete with numbers of trainings and terms that overlap: a
  training is taken from the one that ends earlier (then starts earlier, then was issued
  earlier) while it has trainings left, then from the next one valid on that day. A
  training that no membership valid on its day can take is **over the limit** of the
  latest-ending one valid on that day: after a renewal the old and the new membership
  overlap, and the excess belongs on the current one. Such a mark is never refused: it
  is only shown.
* A membership by time only takes no part in the count: it uses nothing and does not
  shield a counted membership of the same days from being used.
* A private training (``TrainingVisit.private``) is charged by the same rules, but only to
  a membership whose plan counts private trainings (``MembershipPlan.counts_private``);
  without one it is charged to nobody. The plan is asked every time, so switching the
  setting counts for memberships already issued. The one that ends earlier still comes
  first for a group training, whether or not it counts private ones; of two that end on
  one day the one that does not count them comes first.
* An open freeze period (no last day yet) freezes every day from its first one, so the
  count does not depend on what day it is today.

The marks come through ``athlete.training_visits`` (the attendance and the private
training modules answer), so this module imports neither. With no module recording
trainings switched on in the club nothing is counted: a membership then shows its number
only. With only the private trainings on, that holds for the memberships whose plan does
not count them.

What is read: memberships whose terms do not overlap share no training, so a count
reads the attendance of the days covered by the memberships asked for and by those that
overlap them (directly or through a chain of overlaps), not the athlete's whole history.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.modules.athletes.extensions import AthleteFlag, TrainingVisit
from app.modules.athletes.training import records_visits, training_visits
from app.modules.membership import domain
from app.modules.membership.domain import FRESH_DAYS, LOW_SESSIONS, Span, Status, running_low
from app.modules.membership.models import Membership, MembershipFreeze, MembershipPlan

LOW = "low"  # running low: see domain.running_low
USED_UP = "used_up"
# A membership that ran low or was used up longer ago than ``FRESH_DAYS`` is no news: it
# is not told to a recipient who appears later (a new rule, a new address, a parent's
# account).
# Athletes whose terms start within this many days of each other are read in one query.
SPAN_DAYS = 92


@dataclass(frozen=True)
class Counted:
    """What the count needs to know of a membership with a number of trainings. ``end``
    is the last day with the freeze periods that have an end (``domain.known_end``);
    ``frozen`` are the periods themselves."""

    id: str
    start: date
    end: date
    total: int
    before: int = 0
    created: datetime | None = None
    frozen: tuple[Span, ...] = ()
    private: bool = False  # private trainings are charged too

    def covers(self, day: date) -> bool:
        """A training of this day can be charged: the day is in the term and not frozen."""
        return self.start <= day <= self.end and not any(s.covers(day) for s in self.frozen)

    def takes(self, visit: TrainingVisit) -> bool:
        """This training can be charged: its day (``covers``) and its kind."""
        return self.covers(visit.on) and (self.private or not visit.private)

    @property
    def order(self) -> tuple[date, bool, date, str, str]:
        """Which membership a training is taken from first. Of two that end on one day the
        one that private trainings cannot use: the other's are kept for those."""
        issued = self.created.isoformat() if self.created else ""
        return (self.end, self.private, self.start, issued, self.id)


@dataclass(frozen=True)
class Taken:
    """A training a membership was charged with; ``over``: beyond its number."""

    visit: TrainingVisit
    over: bool = False


@dataclass(frozen=True)
class Usage:
    """The trainings of one membership: the number, what is used and what is left."""

    total: int
    before: int = 0
    taken: tuple[Taken, ...] = ()  # oldest first
    # False: no module that records trainings is on in the club; only ``total`` and
    # ``before`` mean something then.
    counted: bool = True

    @property
    def used(self) -> int:
        """Used within the number: the trainings used before plus the counted ones."""
        return self.before + sum(1 for t in self.taken if not t.over)

    @property
    def over(self) -> int:
        return sum(1 for t in self.taken if t.over)

    @property
    def left(self) -> int:
        return max(self.total - self.used, 0)

    @property
    def low(self) -> bool:
        return self.counted and running_low(self.left, self.total)

    @property
    def spent(self) -> bool:
        return self.counted and self.left == 0


def allocate(
    memberships: Iterable[Counted], visits: Iterable[TrainingVisit]
) -> dict[str, list[Taken]]:
    """Share the trainings one athlete attended between the athlete's memberships with a
    number of trainings (pure; the rules are in the module docstring). Returns, for every
    membership, the trainings it was charged with, oldest first. A training no membership
    takes (its day, a private one) is charged to nobody."""
    order = sorted(memberships, key=lambda m: m.order)
    room = {m.id: max(m.total - m.before, 0) for m in order}
    out: dict[str, list[Taken]] = {m.id: [] for m in order}
    for visit in sorted(visits, key=lambda v: v.on):  # stable: keeps the order of a day
        valid = [m for m in order if m.takes(visit)]
        if not valid:
            continue
        taker = next((m for m in valid if room[m.id] > 0), None)
        if taker is None:
            out[valid[-1].id].append(Taken(visit, over=True))  # the latest-ending one
        else:
            room[taker.id] -= 1
            out[taker.id].append(Taken(visit))
    return out


def _counted(m: Membership) -> Counted:
    periods = tuple(domain.spans(m))
    return Counted(
        m.id,
        m.start_date,
        domain.known_end(m.end_date, periods),
        m.sessions_total or 0,
        m.sessions_before,
        m.created_at,
        periods,
        m.plan.counts_private,
    )


def _pool(session: Session, club_id: str, athlete_ids: Sequence[str]) -> dict[str, list[Counted]]:
    """Every live membership with a number of trainings of these athletes (not only the
    ones a page shows: an older one may still take the trainings), with its freeze
    periods: two queries per 500 athletes."""
    pool: dict[str, list[Counted]] = {}
    for i in range(0, len(athlete_ids), 500):
        rows = session.execute(
            select(
                Membership.athlete_id,
                Membership.id,
                Membership.start_date,
                Membership.end_date,
                Membership.sessions_total,
                Membership.sessions_before,
                Membership.created_at,
                MembershipPlan.counts_private,
            )
            .join(MembershipPlan, MembershipPlan.id == Membership.plan_id)
            .where(
                Membership.club_id == club_id,
                Membership.deleted_at.is_(None),
                Membership.sessions_total.is_not(None),
                Membership.athlete_id.in_(athlete_ids[i : i + 500]),
            )
        ).all()
        if not rows:
            continue
        frozen: dict[str, list[Span]] = {}
        periods = session.execute(
            select(
                MembershipFreeze.membership_id,
                MembershipFreeze.start_date,
                MembershipFreeze.end_date,
            )
            .join(Membership, Membership.id == MembershipFreeze.membership_id)
            .where(
                MembershipFreeze.club_id == club_id,
                MembershipFreeze.deleted_at.is_(None),
                Membership.deleted_at.is_(None),
                Membership.sessions_total.is_not(None),
                Membership.athlete_id.in_(athlete_ids[i : i + 500]),
            )
        )
        for membership_id, first, last in periods:
            frozen.setdefault(membership_id, []).append(Span(first, last))
        for athlete_id, mid, start, end, total, before, created, private in rows:
            spans = tuple(frozen.get(mid, ()))
            pool.setdefault(athlete_id, []).append(
                Counted(
                    mid,
                    start,
                    domain.known_end(end, spans),
                    total or 0,
                    before,
                    created,
                    spans,
                    private,
                )
            )
    return pool


def overlapping(pool: Sequence[Counted], asked: Collection[str]) -> list[Counted]:
    """The memberships of one athlete that can share a training with the ``asked`` ones
    (by id): those and every one whose term overlaps them, directly or through a chain of
    overlaps (pure). A membership outside the chain neither takes their trainings nor
    gives them any."""
    keep = [m for m in pool if m.id in asked]
    rest = [m for m in pool if m.id not in asked]
    grew = bool(keep)
    while grew and rest:
        grew = False
        for m in list(rest):
            if any(m.start <= k.end and k.start <= m.end for k in keep):
                keep.append(m)
                rest.remove(m)
                grew = True
    return keep


def _visits(
    session: Session, club_id: str, terms: dict[str, list[Counted]]
) -> dict[str, list[TrainingVisit]] | None:
    """The trainings each athlete attended inside the athlete's ``terms``, per athlete.
    None: nothing is counted in the club. Athletes whose terms start close to each other
    are read together, so one athlete's membership of years ago does not make the query
    read those years for everybody."""
    spans = sorted(
        (min(m.start for m in ms), max(m.end for m in ms), athlete_id)
        for athlete_id, ms in terms.items()
        if ms
    )
    batches: list[tuple[date, date, list[str]]] = []
    for start, end, athlete_id in spans:
        if batches and (start - batches[-1][0]).days <= SPAN_DAYS:
            first, last, ids = batches[-1]
            batches[-1] = (first, max(last, end), [*ids, athlete_id])
        else:
            batches.append((start, end, [athlete_id]))
    out: dict[str, list[TrainingVisit]] = {}
    for first, last, ids in batches:
        found = training_visits(session, club_id, ids, first, last)
        if found is None:
            return None
        for visit in found:
            out.setdefault(visit.athlete_id, []).append(visit)
    return out


def usage_of(session: Session, club_id: str, memberships: Iterable[Membership]) -> dict[str, Usage]:
    """The trainings of each of ``memberships`` that has a number of them, by membership
    id (a membership by time only is not in the answer). Two queries for a page of
    memberships (per 500 athletes), none when no membership has a number. It reads by
    club only and asks nobody's permission: the caller shows the numbers to those who
    may read the memberships it passed in."""
    asked = [m for m in memberships if m.sessions_total is not None]
    if not asked:
        return {}
    pool = _pool(session, club_id, list({m.athlete_id for m in asked}))
    # A deleted membership is counted as if it were restored, next to the live ones.
    wider = {m.athlete_id: list(pool.get(m.athlete_id, [])) for m in asked}
    for m in asked:
        if m.deleted_at is not None:
            wider[m.athlete_id].append(_counted(m))
    ids = {m.id for m in asked}
    visits = _visits(session, club_id, {a: overlapping(ms, ids) for a, ms in wider.items()})
    if visits is None:
        return {m.id: Usage(m.sessions_total or 0, m.sessions_before, counted=False) for m in asked}
    # With attendance off only private trainings are known: nothing can be said about a
    # membership they are not charged to.
    marks = records_visits(session, club_id)
    out: dict[str, Usage] = {}
    shared: dict[str, dict[str, list[Taken]]] = {}
    for m in asked:
        # The memberships outside the chain get no trainings here (theirs were not
        # read); nobody asked about them.
        mine = visits.get(m.athlete_id, [])
        if m.deleted_at is not None:
            taken = allocate([*pool.get(m.athlete_id, []), _counted(m)], mine)[m.id]
        else:
            if m.athlete_id not in shared:
                shared[m.athlete_id] = allocate(pool.get(m.athlete_id, []), mine)
            taken = shared[m.athlete_id].get(m.id, [])
        counted = marks or m.plan.counts_private
        out[m.id] = Usage(m.sessions_total or 0, m.sessions_before, tuple(taken), counted)
    return out


def left_of(usage: Usage | None) -> int | None:
    """Trainings left, for the state of a membership; None: by time only (or nothing is
    counted in the club)."""
    return usage.left if usage is not None and usage.counted else None


def state(m: Membership, today: date, usage: Usage | None) -> Status:
    """The state of a membership with its trainings taken into account."""
    return domain.status(m, today, left_of(usage))


def has_sessions(session: Session, club_id: str) -> bool:
    """The club counts trainings somewhere: a plan or a membership has a number of them.
    Without it the screens look as they did before (no tab, column or widget row)."""
    plan = select(MembershipPlan.id).where(
        MembershipPlan.club_id == club_id,
        MembershipPlan.deleted_at.is_(None),
        MembershipPlan.sessions_count.is_not(None),
    )
    if session.scalar(plan.limit(1)) is not None:
        return True
    issued = select(Membership.id).where(
        Membership.club_id == club_id,
        Membership.deleted_at.is_(None),
        Membership.sessions_total.is_not(None),
    )
    return session.scalar(issued.limit(1)) is not None


# ---- private trainings ------------------------------------------------------------------

CHARGED = "charged"  # one training of the membership's number is used
OVER = "over"  # its trainings were used up before
BY_TIME = "by_time"  # a membership by time only: there is no number to take it from
NOT_COUNTED = "not_counted"  # the plans of the athlete's memberships do not count private ones
FROZEN = "frozen"  # the day is frozen in the membership
NO_MEMBERSHIP = "none"  # no membership is valid on the day


@dataclass(frozen=True)
class Charge:
    """What one private training does (or would do, when it is not held yet) to the
    memberships of one athlete."""

    state: str
    membership_id: str = ""
    plan: str = ""
    left: int = 0  # of ``total``, with this training taken
    total: int = 0


def private_charges(
    session: Session,
    club_id: str,
    visits: Sequence[TrainingVisit],
    planned: Sequence[TrainingVisit] = (),
) -> dict[tuple[str, str], Charge]:
    """The charge of every private training in ``visits``, by (training id, athlete id).
    A held one is read from the count itself; one that is not in the count yet is tried
    next to what is counted now and to the trainings before it in ``planned`` (all that
    are planned for these athletes, in the order they will take place), as if those had
    been held. No viewer: the caller decides who may see it."""
    ids = list({v.athlete_id for v in visits})
    owned: dict[str, list[Membership]] = {}
    for i in range(0, len(ids), 500):
        for m in session.scalars(
            select(Membership)
            .where(
                Membership.club_id == club_id,
                Membership.deleted_at.is_(None),
                Membership.athlete_id.in_(ids[i : i + 500]),
            )
            .order_by(Membership.end_date, Membership.id)
        ):
            owned.setdefault(m.athlete_id, []).append(m)
    pool = {a: [_counted(m) for m in ms if m.sessions_total is not None] for a, ms in owned.items()}
    asked: dict[str, list[TrainingVisit]] = {}
    for v in visits:
        asked.setdefault(v.athlete_id, []).append(v)
    queue: dict[str, list[TrainingVisit]] = {}
    for v in planned:
        queue.setdefault(v.athlete_id, []).append(v)
    terms = {}
    for a, vs in asked.items():
        mine = pool.get(a, [])
        taking = {m.id for m in mine for v in [*vs, *queue.get(a, ())] if m.takes(v)}
        terms[a] = overlapping(mine, taking)
    known = _visits(session, club_id, terms) or {}
    out: dict[tuple[str, str], Charge] = {}
    for athlete_id, vs in asked.items():
        real = known.get(athlete_id, [])
        held = {x.training_id for x in real if x.private}
        base = allocate(terms[athlete_id], real)
        for v in vs:
            taken = base
            if v.training_id not in held:
                line = queue.get(athlete_id, [])
                place = next((i for i, x in enumerate(line) if x.training_id == v.training_id), 0)
                taken = allocate(terms[athlete_id], [*real, *line[:place], v])
            out[(v.training_id, athlete_id)] = _charge(owned.get(athlete_id, []), taken, v)
    return out


def _charge(
    owned: Sequence[Membership], taken: dict[str, list[Taken]], visit: TrainingVisit
) -> Charge:
    for m in owned:
        for x in taken.get(m.id, ()):
            if x.visit.private and x.visit.training_id == visit.training_id:
                usage = Usage(m.sessions_total or 0, m.sessions_before, tuple(taken[m.id]))
                state = OVER if x.over else CHARGED
                return Charge(state, m.id, m.plan.name, usage.left, usage.total)
    valid = [m for m in owned if valid_on(m, visit.on)]
    timed = next((m for m in valid if m.plan.counts_private and m.sessions_total is None), None)
    if timed is not None:
        return Charge(BY_TIME, timed.id, timed.plan.name)
    if valid:
        return Charge(NOT_COUNTED, valid[0].id, valid[0].plan.name)
    stopped = next((m for m in owned if domain.frozen_on(domain.spans(m), visit.on)), None)
    if stopped is not None:
        return Charge(FROZEN, stopped.id, stopped.plan.name)
    return Charge(NO_MEMBERSHIP)


# ---- the attendance sheet ---------------------------------------------------------------


def _frozen_on(session: Session, club_id: str, athlete_ids: Sequence[str], day: date) -> set[str]:
    """The athletes whose membership is frozen on ``day`` and who have no other one
    (of any kind) that is valid that day: somebody who trains on the next membership
    while a freeze was forgotten on the old one is not "frozen"."""
    frozen: set[str] = set()
    for i in range(0, len(athlete_ids), 500):
        frozen.update(
            session.scalars(
                select(Membership.athlete_id)
                .join(MembershipFreeze, MembershipFreeze.membership_id == Membership.id)
                .where(
                    Membership.club_id == club_id,
                    Membership.deleted_at.is_(None),
                    Membership.athlete_id.in_(athlete_ids[i : i + 500]),
                    MembershipFreeze.deleted_at.is_(None),
                    MembershipFreeze.start_date <= day,
                    or_(MembershipFreeze.end_date.is_(None), MembershipFreeze.end_date >= day),
                )
            )
        )
    if not frozen:
        return frozen
    # Only the few athletes with a freeze that day are looked at again.
    own = session.scalars(
        select(Membership).where(
            Membership.club_id == club_id,
            Membership.deleted_at.is_(None),
            Membership.athlete_id.in_(frozen),
            Membership.start_date <= day,
        )
    )
    valid = {m.athlete_id for m in own if valid_on(m, day)}
    return frozen - valid


def valid_on(m: Membership, day: date) -> bool:
    """The athlete may train on this membership on ``day``: the day is in its term and
    not frozen. The term ends on the last day that is known (``domain.last_day``): every
    day after it that a freeze without an end has added is a frozen day."""
    periods = domain.spans(m)
    return (
        m.start_date <= day <= domain.known_end(m.end_date, periods)
        and domain.frozen_on(periods, day) is None
    )


def sheet_flags(
    session: Session, ctx: ClubContext, athlete_ids: list[str], t: Any, day: date
) -> dict[str, list[AthleteFlag]]:
    """``athlete.flags`` for the sheet of a training on ``day``: who has one or two
    trainings left, whose membership is used up, whose mark of that day is over the
    limit and whose membership is frozen that day. It tells what is saved, about the
    memberships valid on that day; an athlete with several of them is told about all of
    them together. "Frozen" is said only when the athlete has no other membership valid
    that day (with a number of trainings or by time): then a present mark uses nothing
    and the athlete trains on nothing, which the coach should know before the
    training."""
    frozen = _frozen_on(session, ctx.club_id, athlete_ids, day)
    pool = {
        athlete_id: ms
        for athlete_id, ms in _pool(session, ctx.club_id, athlete_ids).items()
        if any(m.covers(day) for m in ms)
    }
    visits = (
        _visits(
            session,
            ctx.club_id,
            {
                athlete_id: overlapping(ms, {m.id for m in ms if m.covers(day)})
                for athlete_id, ms in pool.items()
            },
        )
        if pool
        else {}
    )
    out: dict[str, list[AthleteFlag]] = {}
    if visits is not None:  # None: trainings are not counted in the club
        for athlete_id, ms in pool.items():
            taken = allocate(ms, visits.get(athlete_id, []))
            flag = _count_flag(
                [Usage(m.total, m.before, tuple(taken[m.id])) for m in ms if m.covers(day)], t, day
            )
            if flag is not None:
                out[athlete_id] = [flag]
    for athlete_id in frozen - set(pool):
        out[athlete_id] = [
            AthleteFlag(
                t.gettext("membership.flag.frozen"),
                "sky",
                t.gettext("membership.flag.frozen_title"),
            )
        ]
    return out


def _count_flag(valid: Sequence[Usage], t: Any, day: date) -> AthleteFlag | None:
    total = sum(u.total for u in valid)
    used = sum(u.used for u in valid)
    left = sum(u.left for u in valid)
    over = sum(u.over for u in valid)
    if any(x.over and x.visit.on == day for u in valid for x in u.taken):
        return AthleteFlag(
            t.gettext("membership.flag.over"),
            "red",
            t.gettext("membership.flag.used_title", used=used + over, total=total),
        )
    if left == 0:
        return AthleteFlag(
            t.gettext("membership.flag.used_up"),
            "red",
            t.gettext("membership.flag.used_up_title", used=used, total=total),
        )
    if running_low(left, total):
        return AthleteFlag(
            t.ngettext("membership.flag.left", left),
            "amber",
            t.gettext("membership.flag.used_title", used=used, total=total),
        )
    return None


# ---- reminders --------------------------------------------------------------------------


@dataclass(frozen=True)
class Occasion:
    """A membership ran low on trainings or used them up: something to tell once."""

    membership_id: str
    kind: str  # LOW | USED_UP
    left: int
    total: int
    on: date  # the day of the training that brought the membership there

    # Days frozen before ``on``: a freeze entered later for days that were already
    # charged gives those trainings back, and the membership can get here again.
    frozen: int = 0

    @property
    def key(self) -> str:
        """What makes it one occasion, with the membership: the kind, the number of
        trainings (a membership whose number was raised can run low again) and the days
        frozen before it (trainings given back by a freeze can be used up again). Not
        the day: a sheet filled in late moves the day, and that is no reason to tell
        twice."""
        key = f"{self.kind}_{self.total}"
        return f"{key}_{self.frozen}" if self.frozen else key


def occasion(
    m: Membership, usage: Usage | None, today: date, *, old: bool = False
) -> Occasion | None:
    """What there is to tell about the trainings of a membership today, or None: it is by
    time only, is not running low, is over by its date (that was told by the date), got
    there more than ``FRESH_DAYS`` ago, or is running low while frozen: its state says
    "frozen" then. "Used up" is told also while a freeze runs, as the state says "used
    up" (it comes before "frozen").

    "Running low" is one occasion (told when two are left and not again when one is
    left), "used up" is another; a reminder keyed by the membership and
    :attr:`Occasion.key` is sent once. ``on`` only says how fresh the news is: the day of
    the training that took the membership there, or the first training charged when the
    trainings used before had done it already. ``old``: also what is no news any more."""
    if usage is None or not usage.counted:
        return None
    if domain.ends_on(m, today) < today:
        return None
    if usage.spent:
        kind, threshold = USED_UP, usage.total
    elif usage.low and domain.frozen_now(m, today) is None:
        kind, threshold = LOW, usage.total - LOW_SESSIONS
    else:
        return None
    reached = threshold - usage.before
    days = [x.visit.on for x in usage.taken if not x.over]
    first = days[0] if days else m.start_date
    on = days[reached - 1] if 1 <= reached <= len(days) else first
    if not old and (today - on).days > FRESH_DAYS:
        return None
    frozen = sum(s.days(on) for s in domain.spans(m) if s.end is not None and s.end < on)
    return Occasion(m.id, kind, usage.left, usage.total, on, frozen)
