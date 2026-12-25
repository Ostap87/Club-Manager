"""Grading readiness: who is due for the next stripe or belt.

The coach sets what they expect before a promotion: months and attended trainings since
the last one. For every active athlete with a belt the list shows the next step and how
far along they are. It is a hint for the coach, never an automatic promotion.

- Next stripe: time and trainings since the last promotion (belt or stripe).
- Next belt: time and trainings with the current belt. It becomes the next step when
  its requirements are met (clubs that do not award every stripe) or when the belt has
  no stripes left.
- The highest belt of a scale is not followed: its degrees are years apart and outside
  what a club grades.

Trainings come from ``athlete.training_count`` (the attendance module). Without it only
the time counts.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionService
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.service import AthleteRepository
from app.modules.athletes.training import training_counts
from app.modules.regalia.models import GradingRule, RankAward
from app.modules.regalia.service import REGALIA, CurrentRank, current_ranks
from app.modules.sport.models import Rank
from app.modules.sport.service import BELT_SCALES, RankService

SOON = 0.8  # this share of every requirement: "soon"
DAYS_IN_MONTH = 30.4375
MAX_MONTHS, MAX_TRAININGS = 240, 5000
STATES = ("ready", "soon", "early")
BJJ_PREFIX = "bjj"  # discipline codes of the sport that has belts


@dataclass(frozen=True)
class Requirement:
    months: int
    trainings: int


DEFAULT_STRIPE = Requirement(4, 30)
DEFAULT_BELT = Requirement(12, 100)


@dataclass(frozen=True)
class Rules:
    stripe: Requirement
    belt: Requirement  # for belts without a rule of their own
    by_rank: Mapping[str, Requirement]  # rank id -> rule of that belt
    # Raw per-belt values as entered (None: the common rule applies), for the form.
    own: Mapping[str, tuple[int | None, int | None]]

    def belt_for(self, rank_id: str) -> Requirement:
        return self.by_rank.get(rank_id, self.belt)


def months_between(start: date, end: date) -> int:
    """Whole months from ``start`` to ``end``."""
    months = (end.year - start.year) * 12 + end.month - start.month
    return max(0, months - (1 if end.day < start.day else 0))


@dataclass(frozen=True)
class Step:
    kind: str  # "stripe" | "belt"
    rank: Rank  # the rank after the step
    stripes: int  # stripes after the step
    since: date  # what the requirement is counted from
    need: Requirement
    months: int
    days: int
    trainings: int | None  # None: nobody counts trainings for this viewer

    @property
    def parts(self) -> list[float]:
        out = []
        if self.need.months:
            out.append(self.days / (self.need.months * DAYS_IN_MONTH))
        if self.need.trainings and self.trainings is not None:
            out.append(self.trainings / self.need.trainings)
        return out

    @property
    def unknown(self) -> bool:
        """Only trainings are required and nobody counts them for this viewer."""
        return self.trainings is None and self.need.trainings > 0 and not self.need.months

    @property
    def ready(self) -> bool:
        if self.unknown or self.months < self.need.months:
            return False
        return self.trainings is None or self.trainings >= self.need.trainings

    @property
    def progress(self) -> float:
        if self.unknown:
            return 0.0
        return 1.0 if self.ready else min([1.0, *self.parts])

    @property
    def state(self) -> str:
        return "ready" if self.ready else ("soon" if self.progress >= SOON else "early")

    @property
    def months_share(self) -> int:
        """0-100 for the progress bar."""
        if not self.need.months:
            return 100
        return min(100, round(100 * self.days / (self.need.months * DAYS_IN_MONTH)))

    @property
    def trainings_share(self) -> int:
        if not self.need.trainings or self.trainings is None:
            return 100
        return min(100, round(100 * self.trainings / self.need.trainings))


@dataclass(frozen=True)
class Row:
    athlete: Athlete
    current: CurrentRank
    step: Step

    @property
    def state(self) -> str:
        return self.step.state


@dataclass
class Readiness:
    rows: list[Row]
    counts: dict[str, int]  # per state, before the ``show`` filter
    no_belt: list[Athlete]  # active BJJ athletes without a belt on record
    with_trainings: bool
    people: int = 0  # active athletes in view, with a belt or not


def awards_by_athlete(
    session: Session, ctx: ClubContext, ids: Sequence[str] | None
) -> dict[str, list[RankAward]]:
    """Live rank awards per athlete; ``ids`` None: of every athlete of the club."""
    stmt = select(RankAward).where(RankAward.club_id == ctx.club_id, RankAward.deleted_at.is_(None))
    out: dict[str, list[RankAward]] = {}
    chunks = [ids[i : i + 500] for i in range(0, len(ids), 500)] if ids is not None else [None]
    for chunk in chunks:
        q = stmt if chunk is None else stmt.where(RankAward.athlete_id.in_(chunk))
        for a in session.scalars(q):
            out.setdefault(a.athlete_id, []).append(a)
    return out


def current_belt(awards: Iterable[RankAward]) -> CurrentRank | None:
    return next((c for c in current_ranks(awards) if c.is_belt), None)


def ladders(ranks: Iterable[Rank]) -> dict[str, list[Rank]]:
    """Active belts per scale, lowest first."""
    out: dict[str, list[Rank]] = {}
    for r in sorted(ranks, key=lambda r: (r.sort_order, r.name)):
        if r.scale in BELT_SCALES and r.is_active:
            out.setdefault(r.scale, []).append(r)
    return out


def next_step(
    cur: CurrentRank,
    ladder: Sequence[Rank],
    rules: Rules,
    today: date,
    trainings: Mapping[str, int | None] | None = None,
) -> Step | None:
    """The promotion the athlete is working towards; None with the highest belt.
    ``trainings``: attended since the last promotion (``stripe``) and with the current
    belt (``belt``)."""
    counted = trainings or {}
    upper = next((r for r in ladder if r.sort_order > cur.rank.sort_order), None)
    if upper is None:
        return None
    last = cur.award.awarded_on

    def step(kind: str, rank: Rank, stripes: int, since: date, need: Requirement) -> Step:
        return Step(
            kind,
            rank,
            stripes,
            since,
            need,
            months_between(since, today),
            max(0, (today - since).days),
            counted.get(kind),
        )

    belt = step("belt", upper, 0, cur.since, rules.belt_for(cur.rank.id))
    if belt.ready or cur.stripes >= cur.rank.max_stripes:
        return belt
    return step("stripe", cur.rank, cur.stripes + 1, last, rules.stripe)


class GradingService:
    def __init__(self, session: Session, ctx: ClubContext, perms: PermissionService) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.athletes = AthleteRepository(session, ctx)
        self._belts: dict[str, list[Rank]] | None = None
        self._people: tuple[list[Athlete], dict[str, CurrentRank]] | None = None

    # ---- rules ------------------------------------------------------------------------

    def can_edit(self) -> bool:
        """Thresholds are the coach's call: whoever may record promotions sets them."""
        return self.perms.decision(f"{REGALIA}.update") == Decision.ALLOW

    def _rule_rows(self) -> dict[str | None, GradingRule]:
        rows = self.session.scalars(
            select(GradingRule)
            .where(GradingRule.club_id == self.ctx.club_id, GradingRule.deleted_at.is_(None))
            .order_by(GradingRule.created_at, GradingRule.id)
        )
        out: dict[str | None, GradingRule] = {}
        for r in rows:
            out.setdefault(r.rank_id, r)
        return out

    def rules(self) -> Rules:
        rows = self._rule_rows()
        common = rows.get(None)

        def pick(value: int | None, default: int) -> int:
            return default if value is None else value

        stripe = Requirement(
            pick(common.stripe_months if common else None, DEFAULT_STRIPE.months),
            pick(common.stripe_trainings if common else None, DEFAULT_STRIPE.trainings),
        )
        belt = Requirement(
            pick(common.belt_months if common else None, DEFAULT_BELT.months),
            pick(common.belt_trainings if common else None, DEFAULT_BELT.trainings),
        )
        # Only belts in use: a rule left on a switched-off belt cannot be seen or edited.
        active = {rank.id for ranks in self.belts().values() for rank in ranks}
        own = {
            rank_id: (r.belt_months, r.belt_trainings)
            for rank_id, r in rows.items()
            if rank_id in active
        }
        by_rank = {
            rank_id: Requirement(pick(m, belt.months), pick(t, belt.trainings))
            for rank_id, (m, t) in own.items()
            if m is not None or t is not None
        }
        return Rules(stripe, belt, by_rank, own)

    def belts(self) -> dict[str, list[Rank]]:
        if self._belts is None:
            self._belts = ladders(RankService(self.session, self.ctx).list(active_only=True))
        return self._belts

    def save_rules(self, raw: Mapping[str, Any]) -> None:
        """``stripe_months``, ``stripe_trainings``, ``belt_months``, ``belt_trainings``
        (empty: the built-in default) and per belt ``months_<rank id>`` /
        ``trainings_<rank id>`` (empty: the common rule)."""
        if not self.can_edit():
            self.perms.require(f"{REGALIA}.update")
        errors: dict[str, str] = {}

        def number(name: str, top: int) -> int | None:
            text = str(raw.get(name) if raw.get(name) is not None else "").strip()
            if not text:
                return None
            try:
                value = int(text)
            except ValueError:
                errors[name] = "athletes.error.number"
                return None
            if not 0 <= value <= top:
                errors[name] = "athletes.error.number"
                return None
            return value

        common = {
            "stripe_months": number("stripe_months", MAX_MONTHS),
            "stripe_trainings": number("stripe_trainings", MAX_TRAININGS),
            "belt_months": number("belt_months", MAX_MONTHS),
            "belt_trainings": number("belt_trainings", MAX_TRAININGS),
        }
        per_belt = {
            rank.id: (
                number(f"months_{rank.id}", MAX_MONTHS),
                number(f"trainings_{rank.id}", MAX_TRAININGS),
            )
            for belts in self.belts().values()
            for rank in belts
        }
        if errors:
            raise ValidationFailed(errors)
        rows = self._rule_rows()
        self._store(rows, None, common)
        for rank_id, (months, count) in per_belt.items():
            if rank_id in rows or months is not None or count is not None:
                self._store(rows, rank_id, {"belt_months": months, "belt_trainings": count})
        for rank_id in rows:  # rules of belts that are no longer in use
            if rank_id is not None and rank_id not in per_belt:
                self._store(rows, rank_id, {"belt_months": None, "belt_trainings": None})

    def _store(
        self, rows: dict[str | None, GradingRule], rank_id: str | None, values: Mapping[str, Any]
    ) -> None:
        row = rows.get(rank_id)
        if row is None:
            row = GradingRule(club_id=self.ctx.club_id, rank_id=rank_id)
            self.session.add(row)
        for name, value in values.items():
            setattr(row, name, value)

    # ---- the list ---------------------------------------------------------------------

    def _trainings(
        self, belts: Mapping[str, CurrentRank]
    ) -> tuple[dict[str, int] | None, dict[str, int] | None]:
        """(since the last promotion, with the current belt) per athlete id."""
        last = training_counts(
            self.session,
            self.ctx,
            self.perms,
            {athlete_id: c.award.awarded_on for athlete_id, c in belts.items()},
        )
        if last is None:
            return None, None
        # Without a stripe since the belt both counts start on the same day.
        longer = {
            athlete_id: c.since for athlete_id, c in belts.items() if c.since != c.award.awarded_on
        }
        whole = training_counts(self.session, self.ctx, self.perms, longer) if longer else {}
        return last, {**last, **(whole or {})}

    def _everybody(self) -> tuple[list[Athlete], dict[str, CurrentRank]]:
        """The active athletes in view and the belts they wear, read once."""
        if self._people is None:
            stmt = self.athletes.query().where(Athlete.status == AthleteStatus.ACTIVE.value)
            people = list(self.athletes.list(stmt.order_by(Athlete.sort_name, Athlete.id)))
            awards = awards_by_athlete(self.session, self.ctx, [a.id for a in people])
            worn = ((a.id, current_belt(awards.get(a.id, ()))) for a in people)
            self._people = people, {k: belt for k, belt in worn if belt is not None}
        return self._people

    def worn_belts(self) -> list[Rank]:
        """The belts somebody in view wears now, lowest first; the highest of a scale has
        no next step and is not on the list."""
        top = {scale: ranks[-1].sort_order for scale, ranks in self.belts().items()}
        worn = (c.rank for c in self._everybody()[1].values())
        ranks = {r.id: r for r in worn if r.sort_order < top.get(r.scale, r.sort_order)}
        return sorted(ranks.values(), key=lambda r: (r.scale, r.sort_order, r.name))

    def readiness(
        self,
        today: date,
        *,
        show: str = "all",
        member_club_id: str = "",
        rank_id: str = "",
        narrow: Select[tuple[str]] | None = None,
    ) -> Readiness:
        """``rank_id``: only those who wear this belt now; ``narrow``: only these athletes."""
        people, belts = self._everybody()
        if member_club_id:
            people = [a for a in people if a.member_club_id == member_club_id]
        if rank_id:
            people = [a for a in people if a.id in belts and belts[a.id].rank.id == rank_id]
        if narrow is not None:
            ids = set(self.session.scalars(narrow))
            people = [a for a in people if a.id in ids]
        belts = {a.id: belts[a.id] for a in people if a.id in belts}
        last, whole = self._trainings(belts)
        rules, scale = self.rules(), self.belts()
        rows = []
        for a in people:
            cur = belts.get(a.id)
            if cur is None:
                continue
            counted = (
                {"stripe": last.get(a.id, 0), "belt": whole.get(a.id, 0)}
                if last is not None and whole is not None
                else None
            )
            step = next_step(cur, scale.get(cur.rank.scale, ()), rules, today, counted)
            if step is not None:
                rows.append(Row(a, cur, step))
        rows.sort(
            key=lambda r: (
                STATES.index(r.state),
                -r.step.progress,
                r.athlete.sort_name,
                r.athlete.id,
            )
        )
        counts = {s: sum(1 for r in rows if r.state == s) for s in STATES}
        if show in STATES:
            rows = [r for r in rows if r.state == show]
        no_belt = [
            a
            for a in people
            if a.id not in belts
            and any((d.code or "").startswith(BJJ_PREFIX) for d in a.disciplines)
        ]
        return Readiness(rows, counts, no_belt, last is not None, len(people))

    def for_athlete(
        self, athlete: Athlete, awards: Iterable[RankAward], today: date
    ) -> Step | None:
        """The next step of one athlete (the profile)."""
        cur = current_belt(awards)
        if cur is None or athlete.status != AthleteStatus.ACTIVE.value:
            return None
        last, whole = self._trainings({athlete.id: cur})
        counted = (
            {"stripe": last.get(athlete.id, 0), "belt": whole.get(athlete.id, 0)}
            if last is not None and whole is not None
            else None
        )
        return next_step(cur, self.belts().get(cur.rank.scale, ()), self.rules(), today, counted)
