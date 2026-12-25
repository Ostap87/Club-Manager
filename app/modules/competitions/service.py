"""Competition services: tournaments, registrations and results."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import Select, extract, func, select
from sqlalchemy.orm import Session, selectinload

from app.core.context import ClubContext
from app.core.db import read_once, utcnow
from app.core.errors import ValidationFailed
from app.core.events.bus import DomainEvent, bus
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.tenancy import TenantRepository
from app.modules.athletes.models import Athlete
from app.modules.athletes.queries import NAMES_ONLY
from app.modules.athletes.records import Cleaner, RecordService
from app.modules.athletes.service import AthleteRepository, DisciplineService, MemberClubService
from app.modules.competitions.models import (
    Registration,
    RegistrationStatus,
    Result,
    Tournament,
    TournamentLevel,
    TournamentRequest,
)
from app.modules.portal.models import ACCEPTED, PENDING
from app.modules.sport.service import FederationService, RankService

TOURNAMENT = "tournament"
RESULTS = "athlete.results"
REGISTRATION_CHECK = "tournament.registration_check"
PLACES = ("1", "2", "3", "0")
MEDAL_COLORS = {1: "amber", 2: "slate", 3: "orange", 0: "muted"}
MAX_FIGHTS = 100


@dataclass(frozen=True, kw_only=True)
class AthleteRegistered(DomainEvent):
    """An athlete was entered into a tournament."""

    athlete_id: str
    tournament_id: str
    registration_id: str
    starts_on: str


@dataclass(frozen=True, kw_only=True)
class TournamentRequested(DomainEvent):
    """A family asked from the cabinet to take part in a tournament."""

    request_id: str


@dataclass(frozen=True, kw_only=True)
class TournamentRequestDecided(DomainEvent):
    """The request was answered: the athlete is on the club's list, or it was declined."""

    request_id: str


@dataclass(frozen=True, kw_only=True)
class ResultAdded(DomainEvent):
    """A competition result was recorded for an athlete."""

    athlete_id: str
    result_id: str
    tournament_id: str | None
    event_date: str
    place: int


# ---- extension point: registration checks ---------------------------------------------

type Entry = tuple[Athlete, Tournament]


@dataclass(frozen=True)
class RegistrationWarning:
    """``key``: the i18n key of the warning; ``detail``: that of the words after it (the
    dates that do not agree) with their ``values``."""

    key: str
    detail: str = ""
    values: Mapping[str, str] = field(default_factory=dict)


type Warnings = dict[tuple[str, str], list[RegistrationWarning]]


@dataclass(frozen=True)
class RegistrationCheck:
    """Contributed by other modules (e.g. insurance) to warn about a registration.

    ``check(session, ctx, entries)`` gets every (athlete, tournament) of the page at once
    and returns the warnings by ``(athlete id, tournament id)``: the number
    of its queries must not depend on the number of entries. It must not block the
    registration, only inform the coach.
    """

    resource: str  # read permission needed for the warning to be shown
    check: Callable[[Session, ClubContext, Sequence[Entry]], Warnings]


def registration_warnings(
    session: Session, ctx: ClubContext, perms: PermissionService, entries: Sequence[Entry]
) -> Warnings:
    """The warnings of every module, by ``(athlete id, tournament id)``."""
    out: Warnings = {}
    if not entries:
        return out
    access = ModuleAccess(session, ctx.club_id)
    for module, item in registry.extensions(REGISTRATION_CHECK):
        if not access.is_enabled(module, ctx.actor.role) or not perms.can_read(item.resource):
            continue
        for key, found in item.check(session, ctx, entries).items():
            out.setdefault(key, []).extend(found)
    return out


# ---- tournaments ----------------------------------------------------------------------


class TournamentRepository(TenantRepository[Tournament]):
    model = Tournament


class TournamentService:
    fields = (
        "name",
        "starts_on",
        "ends_on",
        "location",
        "organizer",
        "federation_id",
        "level",
        "registration_deadline",
        "url",
        "notes",
        "member_club_id",
        "hidden",
    )

    def __init__(
        self, session: Session, ctx: ClubContext, perms: PermissionService | None = None
    ) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms or PermissionService(session, ctx.actor)
        self.repo = TournamentRepository(session, ctx)
        self.athletes = AthleteRepository(session, ctx)

    # ---- queries ----------------------------------------------------------------------

    def can_write(self) -> bool:
        return self.perms.decision(f"{TOURNAMENT}.create") == Decision.ALLOW

    def list(self, *, upcoming: bool | None = None, today: date | None = None) -> list[Tournament]:
        today = today or self.ctx.today()
        stmt = self.repo.query()
        last_day = func.coalesce(Tournament.ends_on, Tournament.starts_on)
        if upcoming is True:
            coming = stmt.where(last_day >= today).order_by(
                Tournament.starts_on, Tournament.name, Tournament.id
            )
            # Two blocks of the home page ask for the same ones.
            ctx = self.ctx
            key = ("tournaments.coming", ctx.club_id, ctx.actor, ctx.include_deleted, today)
            return [*read_once(self.session, key, lambda: self.repo.list(coming))]
        if upcoming is False:
            stmt = stmt.where(last_day < today).order_by(Tournament.starts_on.desc(), Tournament.id)
        else:
            stmt = stmt.order_by(Tournament.starts_on.desc(), Tournament.id)
        return list(self.repo.list(stmt))

    def get(self, tournament_id: str) -> Tournament:
        return self.repo.get(tournament_id)

    def _visible_ids(self) -> Select[Any]:
        return self.athletes.query().with_only_columns(Athlete.id)

    def registrations(self, t: Tournament) -> list[Registration]:
        stmt = (
            select(Registration)
            .join(Athlete, Athlete.id == Registration.athlete_id)
            .where(
                Registration.club_id == self.ctx.club_id,
                Registration.deleted_at.is_(None),
                Registration.tournament_id == t.id,
                Registration.athlete_id.in_(self._visible_ids()),
            )
            .options(selectinload(Registration.athlete))
            .order_by(Athlete.sort_name)
        )
        return list(self.session.scalars(stmt))

    def active_registrations(self, tournament_ids: Iterable[str]) -> list[Registration]:
        """Registrations that still stand (not withdrawn) for several tournaments."""
        ids = list(tournament_ids)
        if not ids:
            return []
        stmt = (
            select(Registration)
            .where(
                Registration.club_id == self.ctx.club_id,
                Registration.deleted_at.is_(None),
                Registration.status != RegistrationStatus.WITHDRAWN.value,
                Registration.tournament_id.in_(ids),
                Registration.athlete_id.in_(self._visible_ids()),
            )
            .options(selectinload(Registration.athlete).options(*NAMES_ONLY))
        )
        return list(self.session.scalars(stmt))

    def results(self, t: Tournament) -> list[Result]:
        stmt = (
            select(Result)
            .join(Athlete, Athlete.id == Result.athlete_id)
            .where(
                Result.club_id == self.ctx.club_id,
                Result.deleted_at.is_(None),
                Result.tournament_id == t.id,
                Result.athlete_id.in_(self._visible_ids()),
            )
            .options(selectinload(Result.athlete))
            .order_by(Result.place == 0, Result.place, Athlete.sort_name)
        )
        return list(self.session.scalars(stmt))

    def registration_counts(self, ids: Iterable[str]) -> dict[str, int] | None:
        """How many of the athletes the viewer sees are entered; None: the viewer may not
        read who takes part, so the number is not theirs either."""
        if not self.perms.can_read(RESULTS):
            return None
        ids = list(ids)
        if not ids:
            return {}
        rows = self.session.execute(
            select(Registration.tournament_id, func.count())
            .where(
                Registration.club_id == self.ctx.club_id,
                Registration.deleted_at.is_(None),
                Registration.status != RegistrationStatus.WITHDRAWN.value,
                Registration.tournament_id.in_(ids),
                Registration.athlete_id.in_(self._visible_ids()),
            )
            .group_by(Registration.tournament_id)
        ).all()
        return {tid: int(n) for tid, n in rows}

    # ---- writes -----------------------------------------------------------------------

    def clean(self, raw: Mapping[str, Any], obj: Tournament | None = None) -> dict[str, Any]:
        c = Cleaner(raw, "competitions")
        clubs = {m.id for m in MemberClubService(self.session, self.ctx).visible()}
        if obj is not None and obj.member_club_id:
            clubs.add(obj.member_club_id)  # another club's tournament keeps its club
        feds = {f.id for f in FederationService(self.session, self.ctx).list()}
        values = {
            "name": c.text("name", 200, required=True),
            "starts_on": c.day("starts_on", required=True),
            "ends_on": c.day("ends_on"),
            "location": c.text("location", 200),
            "organizer": c.text("organizer", 200),
            "federation_id": c.choice("federation_id", feds),
            "level": c.choice("level", [x.value for x in TournamentLevel])
            or TournamentLevel.REGIONAL.value,
            "registration_deadline": c.day("registration_deadline"),
            "url": c.text("url", 300),
            "notes": c.long_text("notes", 4000),
            "member_club_id": c.choice("member_club_id", clubs),
            "hidden": c.flag("hidden"),
        }
        start, end = values["starts_on"], values["ends_on"]
        if start and end and end < start:
            c.error("ends_on", "competitions.error.ends_before_start")
        url = values["url"]
        if url and not url.lower().startswith(("http://", "https://")):
            c.error("url", "competitions.error.url")
        c.done()
        return values

    def create(self, raw: Mapping[str, Any]) -> Tournament:
        self.perms.require(f"{TOURNAMENT}.create")
        obj = self.repo.add(Tournament(**self.clean(raw)))
        self.session.flush()
        return obj

    def update(self, obj: Tournament, raw: Mapping[str, Any]) -> Tournament:
        self.perms.require(f"{TOURNAMENT}.update")
        self.repo.update(obj, self.clean(raw, obj))
        self.session.flush()
        return obj

    def can_show(self) -> bool:
        return self.perms.can(f"{TOURNAMENT}.update")

    def show(self, obj: Tournament) -> None:
        """Let the cabinets show the tournament."""
        self.perms.require(f"{TOURNAMENT}.update")
        self.repo.update(obj, {"hidden": False})
        self.session.flush()

    def delete(self, obj: Tournament) -> None:
        if not self.ctx.actor.is_admin:
            raise PermissionDenied(f"{TOURNAMENT}.delete")
        self.repo.soft_delete(obj)

    def snapshot(self, obj: Tournament) -> dict[str, Any]:
        return {f: getattr(obj, f) for f in self.fields}


def kept_tournament(
    session: Session, model: Any, athlete: Athlete, raw: Mapping[str, Any]
) -> Tournament | None:
    """The deleted tournament ``raw`` names, when a live record (``model``) of this athlete
    has it already. Such a record is still corrected while its tournament is in the trash
    and keeps the link, so that a restored tournament has everything it had."""
    found: Tournament | None = session.scalar(
        select(Tournament)
        .join(model, model.tournament_id == Tournament.id)
        .where(
            Tournament.id == str(raw.get("tournament_id") or ""),
            Tournament.club_id == athlete.club_id,
            Tournament.deleted_at.is_not(None),
            model.athlete_id == athlete.id,
            model.deleted_at.is_(None),
        )
        .limit(1)
    )
    return found


# ---- registrations --------------------------------------------------------------------


def settle_request(
    session: Session, ctx: ClubContext, row: TournamentRequest, **values: Any
) -> None:
    """Write the answer to a request of a cabinet; the family is told after the commit."""
    for name, value in {**values, "decided_at": utcnow()}.items():
        setattr(row, name, value)
    session.flush()
    bus.publish(
        session,
        TournamentRequestDecided(
            club_id=ctx.club_id, actor_id=ctx.actor.user_id, request_id=row.id
        ),
    )


class RegistrationService(RecordService[Registration]):
    model = Registration
    resource = RESULTS
    entity_type = "tournament_registration"
    fields = ("tournament_id", "discipline_id", "weight_class", "age_category", "status", "notes")
    order_by = (Registration.created_at.desc(),)

    def clean(self, raw: Mapping[str, Any], athlete: Athlete) -> dict[str, Any]:
        c = Cleaner(raw, "competitions")
        tournaments = {t.id for t in TournamentService(self.session, self.ctx, self.perms).list()}
        kept = kept_tournament(self.session, Registration, athlete, raw)
        if kept is not None:
            tournaments.add(kept.id)
        disciplines = {d.id for d in DisciplineService(self.session, self.ctx).list()}
        values = {
            "tournament_id": c.choice("tournament_id", tournaments, required=True),
            "discipline_id": c.choice("discipline_id", disciplines),
            "weight_class": c.text("weight_class", 60),
            "age_category": c.text("age_category", 60),
            "status": c.choice("status", [s.value for s in RegistrationStatus])
            or RegistrationStatus.REGISTERED.value,
            "notes": c.text("notes", 1000),
        }
        c.done()
        return values

    def for_athlete(self, athlete: Athlete) -> list[Registration]:
        items = super().for_athlete(athlete)
        return sorted(items, key=lambda r: r.tournament.starts_on, reverse=True)

    def _held_request(self, athlete_id: str, tournament_id: str) -> TournamentRequest | None:
        """The waiting request of a cabinet, held until the end of the transaction."""
        return self.session.scalar(
            select(TournamentRequest)
            .where(
                TournamentRequest.club_id == self.ctx.club_id,
                TournamentRequest.athlete_id == athlete_id,
                TournamentRequest.tournament_id == tournament_id,
                TournamentRequest.status == PENDING,
                TournamentRequest.deleted_at.is_(None),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    def answer_request(self, obj: Registration) -> None:
        """An athlete who is on the list has no request waiting, however they were
        entered."""
        if obj.status == RegistrationStatus.WITHDRAWN.value:
            return
        row = self._held_request(obj.athlete_id, obj.tournament_id)
        if row is not None:
            settle_request(self.session, self.ctx, row, status=ACCEPTED, registration_id=obj.id)

    def insert(self, athlete: Athlete, values: Mapping[str, Any]) -> Registration:
        # Held before the look for a duplicate: somebody may be approving it right now.
        self._held_request(athlete.id, values["tournament_id"])
        dup = self.session.scalar(
            self.repo.query().where(
                Registration.athlete_id == athlete.id,
                Registration.tournament_id == values["tournament_id"],
                Registration.discipline_id.is_(None)
                if values.get("discipline_id") is None
                else Registration.discipline_id == values["discipline_id"],
            )
        )
        if dup is not None:
            raise ValidationFailed({"tournament_id": "competitions.error.duplicate"})
        return super().insert(athlete, values)

    def after_create(self, obj: Registration, athlete: Athlete) -> None:
        bus.publish(
            self.session,
            AthleteRegistered(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                athlete_id=athlete.id,
                tournament_id=obj.tournament_id,
                registration_id=obj.id,
                starts_on=obj.tournament.starts_on.isoformat(),
            ),
        )
        self.answer_request(obj)

    def apply_update(
        self, obj: Registration, athlete: Athlete, values: Mapping[str, Any]
    ) -> Registration:
        # The request first, then the entry: the order in which an approval holds them, so
        # that the two never wait for each other.
        self._held_request(obj.athlete_id, values.get("tournament_id") or obj.tournament_id)
        return super().apply_update(obj, athlete, values)

    def after_update(self, obj: Registration, athlete: Athlete) -> None:
        self.answer_request(obj)


# ---- results --------------------------------------------------------------------------


class ResultService(RecordService[Result]):
    model = Result
    resource = RESULTS
    entity_type = "competition_result"
    fields = (
        "tournament_id",
        "event_name",
        "event_date",
        "location",
        "discipline_id",
        "weight_class",
        "age_category",
        "rank_id",
        "place",
        "fights",
        "wins",
        "losses",
        "wins_submission",
        "wins_points",
        "wins_ko",
        "notes",
    )
    order_by = (Result.event_date.desc(), Result.created_at.desc())

    def clean(self, raw: Mapping[str, Any], athlete: Athlete) -> dict[str, Any]:
        c = Cleaner(raw, "competitions")
        today = self.ctx.today()
        tournaments = {
            t.id: t for t in TournamentService(self.session, self.ctx, self.perms).list()
        }
        disciplines = {d.id for d in DisciplineService(self.session, self.ctx).list()}
        ranks = set(RankService(self.session, self.ctx).by_id())
        kept = kept_tournament(self.session, Result, athlete, raw)
        if kept is not None:
            tournaments[kept.id] = kept
        tid = c.choice("tournament_id", set(tournaments))
        t = tournaments.get(tid) if tid else None
        name = c.text("event_name", 200) or (t.name if t else None)
        if not name:
            c.error("event_name", "athletes.error.required")
        event_date = c.day("event_date", not_future=today) or (t.starts_on if t else None)
        if event_date is None:
            c.error("event_date", "athletes.error.required")
        elif event_date > today:
            c.error("event_date", "athletes.error.future")
        counts = {
            k: c.integer(k, 0, MAX_FIGHTS, default=0) or 0
            for k in ("fights", "wins", "losses", "wins_submission", "wins_points", "wins_ko")
        }
        if counts["wins"] + counts["losses"] > counts["fights"]:
            if counts["fights"] == 0:
                counts["fights"] = counts["wins"] + counts["losses"]
            else:
                c.error("fights", "competitions.error.fights")
        if counts["wins_submission"] + counts["wins_points"] + counts["wins_ko"] > counts["wins"]:
            c.error("wins", "competitions.error.win_methods")
        values = {
            "tournament_id": tid,
            "event_name": name,
            "event_date": event_date,
            "location": c.text("location", 200) or (t.location if t else None),
            "discipline_id": c.choice("discipline_id", disciplines),
            "weight_class": c.text("weight_class", 60),
            "age_category": c.text("age_category", 60),
            "rank_id": c.choice("rank_id", ranks),
            "place": int(c.choice("place", PLACES) or 0),
            **counts,
            "notes": c.text("notes", 1000),
        }
        c.done()
        return values

    def after_create(self, obj: Result, athlete: Athlete) -> None:
        bus.publish(
            self.session,
            ResultAdded(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                athlete_id=athlete.id,
                result_id=obj.id,
                tournament_id=obj.tournament_id,
                event_date=obj.event_date.isoformat(),
                place=obj.place,
            ),
        )

    def visible(self) -> Select[tuple[Result]]:
        """All results of athletes visible to the actor."""
        ids = self.athletes.query().with_only_columns(Athlete.id)
        return self.repo.query().where(Result.athlete_id.in_(ids))

    def years(self) -> list[int]:
        """The years the actor sees results of, the latest first."""
        year = extract("year", Result.event_date)
        rows = self.session.scalars(self.visible().with_only_columns(year).distinct())
        return sorted((int(y) for y in rows), reverse=True)

    def tournaments(self) -> list[Tournament]:
        """The tournaments the actor sees results of, the latest first."""
        held = self.visible().with_only_columns(Result.tournament_id)
        repo = TournamentRepository(self.session, self.ctx)
        stmt = repo.query().where(Tournament.id.in_(held.where(Result.tournament_id.is_not(None))))
        return list(repo.list(stmt.order_by(Tournament.starts_on.desc(), Tournament.name)))

    def summary(self, stmt: Select[Any]) -> MedalSummary:
        """``summarize`` of what ``stmt`` selects, counted by the database."""
        sums = (Result.fights, Result.wins, Result.losses)
        methods = (Result.wins_submission, Result.wins_points, Result.wins_ko)
        rows = self.session.execute(
            stmt.with_only_columns(
                Result.place, func.count(), *(func.sum(c) for c in (*sums, *methods))
            )
            .order_by(None)
            .group_by(Result.place)
        )
        out = MedalSummary()
        for place, n, *figures in rows:
            out.add(int(place), int(n), *(int(x or 0) for x in figures))
        return out

    def medals(self, stmt: Select[Any]) -> list[YearBar]:
        """``medals_by_year`` of what ``stmt`` selects."""
        year = extract("year", Result.event_date)
        rows = self.session.execute(
            stmt.with_only_columns(year, Result.place, func.count())
            .order_by(None)
            .group_by(year, Result.place)
        )
        return year_bars((int(y), int(place), int(n)) for y, place, n in rows)

    def load(self, ids: Sequence[str]) -> list[Result]:
        """These results with their athletes, in this order."""
        found: dict[str, Result] = {}
        for i in range(0, len(ids), 500):
            stmt = self.visible().where(Result.id.in_(ids[i : i + 500]))
            for r in self.session.scalars(stmt.options(selectinload(Result.athlete))):
                found[r.id] = r
        return [found[i] for i in ids if i in found]


def registration_service(session: Session, ctx: ClubContext) -> RegistrationService:
    return RegistrationService(session, ctx, PermissionService(session, ctx.actor))


def result_service(session: Session, ctx: ClubContext) -> ResultService:
    return ResultService(session, ctx, PermissionService(session, ctx.actor))


# ---- statistics -----------------------------------------------------------------------


@dataclass
class MedalSummary:
    gold: int = 0
    silver: int = 0
    bronze: int = 0
    participated: int = 0
    fights: int = 0
    wins: int = 0
    losses: int = 0
    by_method: Counter[str] = field(default_factory=Counter)

    def add(
        self,
        place: int,
        n: int,
        fights: int,
        wins: int,
        losses: int,
        submission: int,
        points: int,
        ko: int,
    ) -> None:
        """``n`` results of one place and the sums of their fights."""
        if place == 1:
            self.gold += n
        elif place == 2:
            self.silver += n
        elif place == 3:
            self.bronze += n
        else:
            self.participated += n
        self.fights += fights
        self.wins += wins
        self.losses += losses
        self.by_method.update({"submission": submission, "points": points, "ko": ko})

    @property
    def medals(self) -> int:
        return self.gold + self.silver + self.bronze

    @property
    def events(self) -> int:
        return self.medals + self.participated

    @property
    def win_rate(self) -> int | None:
        decided = self.wins + self.losses
        return round(100 * self.wins / decided) if decided else None


def summarize(results: Iterable[Result]) -> MedalSummary:
    s = MedalSummary()
    for r in results:
        methods = (r.wins_submission, r.wins_points, r.wins_ko)
        s.add(r.place, 1, r.fights, r.wins, r.losses, *methods)
    return s


@dataclass(frozen=True)
class YearBar:
    year: int
    gold: int
    silver: int
    bronze: int
    other: int

    @property
    def total(self) -> int:
        return self.gold + self.silver + self.bronze + self.other


def medals_by_year(results: Iterable[Result]) -> list[YearBar]:
    return year_bars((r.event_date.year, r.place, 1) for r in results)


def year_bars(counts: Iterable[tuple[int, int, int]]) -> list[YearBar]:
    """Per-year stacked counts for the medals chart, without gaps between years, from
    (year, place, how many)."""
    years: dict[int, Counter[int]] = {}
    for year, place, n in counts:
        years.setdefault(year, Counter())[place if place in (1, 2, 3) else 0] += n
    if not years:
        return []
    lo, hi = min(years), max(years)
    lo = max(lo, hi - 9)  # at most ten bars
    return [
        YearBar(
            y,
            years.get(y, Counter())[1],
            years.get(y, Counter())[2],
            years.get(y, Counter())[3],
            years.get(y, Counter())[0],
        )
        for y in range(lo, hi + 1)
    ]


# ---- change-request formatters --------------------------------------------------------


def tournament_label(session: Session, ctx: ClubContext, value: Any, _t: Any) -> str:
    try:
        return TournamentRepository(session, ctx).get(str(value), include_deleted=True).name
    except Exception:
        return str(value)


def place_label(_s: Session, _c: ClubContext, value: Any, t: Any) -> str:
    return str(t.gettext(f"competitions.place.{value}"))


def status_label(_s: Session, _c: ClubContext, value: Any, t: Any) -> str:
    return str(t.gettext(f"competitions.status.{value}"))


def rank_label(session: Session, ctx: ClubContext, value: Any, _t: Any) -> str:
    rank = RankService(session, ctx).by_id().get(str(value))
    return rank.name if rank else str(value)


def discipline_label(session: Session, ctx: ClubContext, value: Any, _t: Any) -> str:
    for d in DisciplineService(session, ctx).list():
        if d.id == value:
            return str(d.name)
    return str(value)
