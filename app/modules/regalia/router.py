"""Regalia routes, profile section, header badges and timeline."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from sqlalchemy.orm import Session

from app.core.auth.deps import ClubCtx, DbSession
from app.core.context import ClubContext
from app.core.ui import hidden_ui
from app.modules.athletes.extensions import HeaderBadge, TimelineEntry
from app.modules.athletes.models import Athlete
from app.modules.athletes.record_routes import mount_record_routes
from app.modules.athletes.service import DisciplineService
from app.modules.regalia.grading import GradingService
from app.modules.regalia.models import RankAward, Title, TitleKind
from app.modules.regalia.schemas import (
    CurrentRankOut,
    RankAwardIn,
    RankAwardOut,
    TitleIn,
    TitleOut,
)
from app.modules.regalia.service import (
    RankAwardService,
    TitleService,
    award_service,
    current_ranks,
    is_belt,
    title_service,
)
from app.modules.sport.service import SCALES, FederationService, RankService

web = APIRouter()
api = APIRouter(tags=["regalia"])
GRADING_NAV = "nav:/grading"


# ---- profile section ------------------------------------------------------------------


def profile_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    awards_svc = award_service(session, ctx)
    titles_svc = title_service(session, ctx)
    awards = awards_svc.for_athlete(athlete)
    ranks = RankService(session, ctx)
    scales = ranks.scales()
    active = ranks.list(active_only=True)
    used = {a.rank_id for a in awards}
    options = active + [r for r in ranks.list() if r.id in used and r not in active]
    grouped = [(s, [r for r in options if r.scale == s]) for s in scales]
    grading = GradingService(session, ctx, awards_svc.perms)
    return {
        "current": current_ranks(awards),
        # Not for those from whom the administrator hid the grading list.
        "next_step": None
        if GRADING_NAV in hidden_ui(session, ctx.actor)
        else grading.for_athlete(athlete, awards, ctx.today()),
        "awards": awards,
        "titles": titles_svc.for_athlete(athlete),
        "rank_groups": [(s, rs) for s, rs in grouped if rs],
        "known_scales": SCALES,
        "disciplines": DisciplineService(session, ctx).list(active_only=True),
        "federations": FederationService(session, ctx).list(active_only=True),
        "kinds": [k.value for k in TitleKind],
        "decision": awards_svc.decision("create").value,
        "edit_decision": awards_svc.decision("update").value,
        "is_belt": is_belt,
    }


def header_badges(session: Session, ctx: ClubContext, athlete: Athlete) -> list[HeaderBadge]:
    out = []
    for cur in current_ranks(award_service(session, ctx).for_athlete(athlete)):
        if cur.is_belt:
            out.append(
                HeaderBadge(
                    label=cur.rank.label,
                    color=cur.rank.color,
                    kind="belt",
                    stripes=cur.stripes,
                    title=cur.rank.name,
                )
            )
        else:
            disc = cur.award.discipline.name if cur.award.discipline else ""
            out.append(
                HeaderBadge(
                    label=f"{disc} · {cur.rank.label}" if disc else cur.rank.label,
                    color=cur.rank.color,
                    title=cur.rank.name,
                )
            )
    return out


def timeline(session: Session, ctx: ClubContext, athlete: Athlete, t: Any) -> list[TimelineEntry]:
    href = f"/athletes/{athlete.id}#regalia"
    out = []
    for a in award_service(session, ctx).for_athlete(athlete):
        if is_belt(a.rank):
            title = t.gettext("regalia.timeline.belt", rank=a.rank.name)
            if a.stripes:
                title = t.gettext("regalia.timeline.belt_stripes", rank=a.rank.name, n=a.stripes)
        else:
            title = t.gettext("regalia.timeline.rank", rank=a.rank.name)
        sub = " · ".join(
            x for x in (a.discipline.name if a.discipline else "", a.awarded_by or "") if x
        )
        out.append(TimelineEntry(a.awarded_on, "rank", title, sub, "star", a.rank.color, href))
    for ttl in title_service(session, ctx).for_athlete(athlete):
        if ttl.awarded_on:
            out.append(
                TimelineEntry(
                    ttl.awarded_on, "title", ttl.name, ttl.issuer or "", "trophy", "amber", href
                )
            )
    return out


# ---- record routes --------------------------------------------------------------------


def _award_out(a: RankAward) -> dict[str, Any]:
    return {
        "id": a.id,
        "athlete_id": a.athlete_id,
        "rank_id": a.rank_id,
        "rank": a.rank.name,
        "scale": a.rank.scale,
        "stripes": a.stripes,
        "awarded_on": a.awarded_on,
        "discipline_id": a.discipline_id,
        "federation_id": a.federation_id,
        "awarded_by": a.awarded_by,
        "certificate_no": a.certificate_no,
        "notes": a.notes,
    }


def _title_out(x: Title) -> dict[str, Any]:
    return {
        "id": x.id,
        "athlete_id": x.athlete_id,
        "kind": x.kind,
        "name": x.name,
        "discipline_id": x.discipline_id,
        "awarded_on": x.awarded_on,
        "issuer": x.issuer,
        "notes": x.notes,
    }


def _awards(session: Session, ctx: ClubContext) -> RankAwardService:
    return award_service(session, ctx)


def _titles(session: Session, ctx: ClubContext) -> TitleService:
    return title_service(session, ctx)


mount_record_routes(
    web,
    api,
    path="ranks",
    factory=_awards,
    anchor="regalia",
    flash_prefix="regalia",
    schema_in=RankAwardIn,
    schema_out=RankAwardOut,
    out=lambda a, _today: _award_out(a),
    tag="regalia",
)
mount_record_routes(
    web,
    api,
    path="titles",
    factory=_titles,
    anchor="regalia",
    flash_prefix="regalia",
    schema_in=TitleIn,
    schema_out=TitleOut,
    out=lambda x, _today: _title_out(x),
    tag="regalia",
)


@api.get("/athletes/{athlete_id}/current-ranks", response_model=list[CurrentRankOut])
def api_current_ranks(athlete_id: str, db: DbSession, ctx: ClubCtx) -> list[CurrentRankOut]:
    """Current belt (with stripes) and current sport rank per discipline."""
    svc = award_service(db, ctx)
    svc.perms.require(f"{svc.resource}.read")
    a = svc.athlete(athlete_id)
    return [
        CurrentRankOut(
            rank_id=c.rank.id,
            rank=c.rank.name,
            scale=c.rank.scale,
            stripes=c.stripes,
            since=c.since,
            stripe_since=c.stripe_since,
            discipline_id=c.award.discipline_id,
        )
        for c in current_ranks(svc.for_athlete(a))
    ]


__all__ = ["api", "header_badges", "profile_context", "timeline", "web"]
