"""Regalia services: rank awards (belts, stripes, sport ranks) and titles."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.events.bus import DomainEvent, bus
from app.core.rbac.service import PermissionService
from app.modules.athletes.models import Athlete, Discipline
from app.modules.athletes.records import Cleaner
from app.modules.athletes.service import DisciplineService
from app.modules.regalia.models import RankAward, Title, TitleKind
from app.modules.sport.models import Federation, Rank
from app.modules.sport.service import (
    BELT_SCALES,
    FederationService,
    RankService,
    SavedRecordService,
    discipline_allowed,
    scale_allowed,
)

REGALIA = "athlete.regalia"
BJJ_GROUP = "bjj"


@dataclass(frozen=True, kw_only=True)
class RankAwarded(DomainEvent):
    """A belt, stripe or sport rank was recorded for an athlete."""

    athlete_id: str
    award_id: str
    rank: str
    scale: str
    stripes: int
    awarded_on: str


def is_belt(rank: Rank) -> bool:
    return rank.scale in BELT_SCALES


def group_key(award: RankAward) -> str:
    """Awards in the same group replace each other: all BJJ belts (kids and adult) form
    one group; any other scale is tracked per discipline."""
    if is_belt(award.rank):
        return BJJ_GROUP
    return f"{award.rank.scale}:{award.discipline_id or ''}"


@dataclass(frozen=True)
class CurrentRank:
    award: RankAward  # latest award in the group
    since: date  # first award of this rank (belt date)

    @property
    def rank(self) -> Rank:
        return self.award.rank

    @property
    def stripes(self) -> int:
        return self.award.stripes

    @property
    def stripe_since(self) -> date | None:
        """Date of the latest stripe, when it differs from the belt date."""
        if self.award.stripes and self.award.awarded_on != self.since:
            return self.award.awarded_on
        return None

    @property
    def is_belt(self) -> bool:
        return is_belt(self.award.rank)


def current_ranks(awards: Iterable[RankAward]) -> list[CurrentRank]:
    """Current rank per group from a set of (non-deleted) awards; belts first."""
    ordered = sorted(awards, key=lambda a: (a.awarded_on, a.created_at))
    latest: dict[str, RankAward] = {}
    for a in ordered:
        latest[group_key(a)] = a
    out = []
    for key, cur in latest.items():
        since = min(
            a.awarded_on for a in ordered if group_key(a) == key and a.rank_id == cur.rank_id
        )
        out.append(CurrentRank(cur, since))
    out.sort(key=lambda c: (not c.is_belt, c.rank.scale, c.rank.sort_order))
    return out


class RankAwardService(SavedRecordService[RankAward]):
    model = RankAward
    resource = REGALIA
    entity_type = "rank_award"
    fields = (
        "rank_id",
        "stripes",
        "awarded_on",
        "discipline_id",
        "federation_id",
        "awarded_by",
        "certificate_no",
        "notes",
    )
    order_by = (RankAward.awarded_on.desc(), RankAward.created_at.desc())

    def clean(self, raw: Mapping[str, Any], athlete: Athlete) -> dict[str, Any]:
        c = Cleaner(raw, "regalia")
        ranks = self.with_saved(RankService(self.session, self.ctx).by_id(), Rank, "rank_id")
        disciplines = self.with_saved(
            {d.id: d for d in DisciplineService(self.session, self.ctx).list()},
            Discipline,
            "discipline_id",
        )
        feds = self.with_saved(
            {f.id: f for f in FederationService(self.session, self.ctx).list()},
            Federation,
            "federation_id",
        )
        rank_id = c.choice("rank_id", set(ranks), required=True)
        stripes = c.integer("stripes", 0, 10, default=0) or 0
        if rank_id and stripes > ranks[rank_id].max_stripes:
            c.error("stripes", "regalia.error.stripes")
        values = {
            "rank_id": rank_id,
            "stripes": stripes,
            "awarded_on": c.day("awarded_on", required=True, not_future=self.ctx.today()),
            "discipline_id": c.choice("discipline_id", set(disciplines)),
            "federation_id": c.choice("federation_id", set(feds)),
            "awarded_by": c.text("awarded_by", 120),
            "certificate_no": c.text("certificate_no", 60),
            "notes": c.text("notes", 1000),
        }
        if rank_id and not is_belt(ranks[rank_id]) and not values["discipline_id"]:
            c.error("discipline_id", "regalia.error.discipline_required")
        fed = feds.get(values["federation_id"] or "")
        # The saved combination stays as it is even if the references changed since.
        saved = self.saved
        same_fed = saved is not None and saved.federation_id == values["federation_id"]
        if fed is not None:
            same_rank = same_fed and saved is not None and saved.rank_id == rank_id
            if rank_id and not same_rank and not scale_allowed(fed, ranks[rank_id].scale):
                c.error("rank_id", "regalia.error.rank_federation")
            disc = disciplines.get(values["discipline_id"] or "")
            same_disc = (
                same_fed and saved is not None and saved.discipline_id == values["discipline_id"]
            )
            if disc is not None and not same_disc and not discipline_allowed(fed, disc):
                c.error("discipline_id", "regalia.error.discipline_federation")
        c.done()
        return values

    def after_create(self, obj: RankAward, athlete: Athlete) -> None:
        bus.publish(
            self.session,
            RankAwarded(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                athlete_id=athlete.id,
                award_id=obj.id,
                rank=obj.rank.code or obj.rank.name,
                scale=obj.rank.scale,
                stripes=obj.stripes,
                awarded_on=obj.awarded_on.isoformat(),
            ),
        )


class TitleService(SavedRecordService[Title]):
    model = Title
    resource = REGALIA
    entity_type = "athlete_title"
    fields = ("kind", "name", "discipline_id", "awarded_on", "issuer", "notes")
    order_by = (Title.awarded_on.desc().nulls_last(), Title.created_at.desc())

    def clean(self, raw: Mapping[str, Any], athlete: Athlete) -> dict[str, Any]:
        c = Cleaner(raw, "regalia")
        disciplines = set(
            self.with_saved(
                {d.id: d for d in DisciplineService(self.session, self.ctx).list()},
                Discipline,
                "discipline_id",
            )
        )
        values = {
            "kind": c.choice("kind", [k.value for k in TitleKind]) or TitleKind.TITLE.value,
            "name": c.text("name", 200, required=True),
            "discipline_id": c.choice("discipline_id", disciplines),
            "awarded_on": c.day("awarded_on", not_future=self.ctx.today()),
            "issuer": c.text("issuer", 200),
            "notes": c.text("notes", 1000),
        }
        c.done()
        return values


def award_service(session: Session, ctx: ClubContext) -> RankAwardService:
    return RankAwardService(session, ctx, PermissionService(session, ctx.actor))


def title_service(session: Session, ctx: ClubContext) -> TitleService:
    return TitleService(session, ctx, PermissionService(session, ctx.actor))


# ---- change-request formatters -----------------------------------------------------------


def rank_label(session: Session, ctx: ClubContext, value: Any, _t: Any) -> str:
    rank = RankService(session, ctx).by_id().get(str(value))
    return rank.name if rank else str(value)


def discipline_label(session: Session, ctx: ClubContext, value: Any, _t: Any) -> str:
    for d in DisciplineService(session, ctx).list():
        if d.id == value:
            return str(d.name)
    return str(value)


def kind_label(_s: Session, _c: ClubContext, value: Any, t: Any) -> str:
    return str(t.gettext(f"regalia.kind.{value}"))
