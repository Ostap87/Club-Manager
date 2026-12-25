"""Regalia routes, profile section, header badges and timeline."""

from __future__ import annotations

from typing import Any

from fastapi import Response
from sqlalchemy.orm import Session

from app.core.auth.deps import ClubCtx, DbSession
from app.core.context import ClubContext
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied
from app.core.tenancy import NotFound
from app.core.ui import hidden_ui
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep
from app.modules.athletes.extensions import HeaderBadge, TimelineEntry, in_cabinet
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
from app.modules.sport.models import Rank
from app.modules.sport.router import safe_prefix
from app.modules.sport.service import (
    SCALES,
    FederationService,
    RankService,
    discipline_allowed,
    federation_disciplines,
    form_disciplines,
    scale_allowed,
)

web = APIRouter()
api = APIRouter(tags=["regalia"])
GRADING_NAV = "nav:/grading"


# ---- profile section ------------------------------------------------------------------


def rank_deps(
    session: Session,
    ctx: ClubContext,
    athlete: Athlete,
    prefix: str,
    federation_id: str | None,
    discipline_id: str | None,
    rank_id: str | None,
    *,
    notes: bool = False,
) -> dict[str, Any]:
    """The dependent fields of a rank award form (discipline, rank) for the chosen
    federation: its disciplines and the ranks of its scales; no federation: all of them.
    ``notes`` (a change in the form): clear the values that do not fit and say so."""
    fed = None
    if federation_id:
        try:
            fed = FederationService(session, ctx).repo.get(federation_id)
        except NotFound:
            fed = None
    t_notes: list[tuple[str, str]] = []
    all_disc, disc = form_disciplines(session, ctx, discipline_id)
    if notes and fed is not None and disc is not None and not discipline_allowed(fed, disc):
        t_notes.append(("sport.deps.reset_discipline", fed.short_name))
        disc = None
    ranks = RankService(session, ctx)
    every = ranks.list()
    rank: Rank | None = next((r for r in every if r.id == rank_id), None)
    if notes and fed is not None and rank is not None and not scale_allowed(fed, rank.scale):
        t_notes.append(("regalia.deps.reset_rank", fed.short_name))
        rank = None
    options = [r for r in every if r.id == (rank.id if rank else None) or r.is_active]
    groups = [
        (s, [r for r in options if r.scale == s and (r is rank or scale_allowed(fed, s))])
        for s in ranks.scales()
    ]
    return {
        "prefix": prefix,
        "url": f"/athletes/{athlete.id}/ranks/fields",
        "federation": fed,
        "disciplines": federation_disciplines(fed, all_disc, keep=disc.id if disc else None),
        "discipline_id": disc.id if disc else None,
        "rank_groups": [(s, rs) for s, rs in groups if rs],
        "rank_id": rank.id if rank else None,
        "known_scales": SCALES,
        "notes": t_notes,
    }


def profile_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    """The level block: current belts and ranks, award history, the award forms."""
    awards_svc = award_service(session, ctx)
    awards = awards_svc.for_athlete(athlete)
    grading = GradingService(session, ctx, awards_svc.perms)
    decision = awards_svc.decision("create").value
    edit_decision = awards_svc.decision("update").value
    feds = FederationService(session, ctx)
    used = {a.federation_id for a in awards if a.federation_id}
    active = feds.list(active_only=True)
    federations = active + [f for f in feds.list() if f.id in used and f not in active]
    deps: dict[str, dict[str, Any]] = {}
    if decision != Decision.DENY.value:
        deps["new"] = rank_deps(session, ctx, athlete, "ra-new", None, None, None)
    if edit_decision != Decision.DENY.value:
        for a in awards:
            deps[a.id] = rank_deps(
                session,
                ctx,
                athlete,
                f"ra-{a.id.lower()}",
                a.federation_id,
                a.discipline_id,
                a.rank_id,
            )
    return {
        "current": current_ranks(awards),
        # Not for those from whom the administrator hid the grading list.
        "next_step": None
        if GRADING_NAV in hidden_ui(session, ctx.actor)
        else grading.for_athlete(athlete, awards, ctx.today()),
        "awards": awards,
        "known_scales": SCALES,
        "federations": federations,
        "decision": decision,
        "edit_decision": edit_decision,
        "is_belt": is_belt,
        "deps": deps,
    }


def achievements_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    """The achievements block: champion titles and other awards."""
    titles_svc = title_service(session, ctx)
    return {
        "titles": titles_svc.for_athlete(athlete),
        "disciplines": DisciplineService(session, ctx).list(active_only=True),
        "kinds": [k.value for k in TitleKind],
        "decision": titles_svc.decision("create").value,
        "edit_decision": titles_svc.decision("update").value,
    }


@web.get("/athletes/{athlete_id}/ranks/fields")
def rank_fields(
    athlete_id: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    prefix: str = "ra-new",
    federation_id: str = "",
    discipline_id: str = "",
    rank_id: str = "",
) -> Response:
    """The dependent fields of a rank award form after the federation or the discipline
    changed (HTMX fragment)."""
    svc = award_service(db, ctx)
    a = svc.athlete(athlete_id)
    allowed = (Decision.ALLOW, Decision.PROPOSE)
    if svc.decision("create") not in allowed and svc.decision("update") not in allowed:
        raise PermissionDenied(f"{svc.resource}.update")
    deps = rank_deps(
        db,
        ctx,
        a,
        safe_prefix(prefix),
        federation_id or None,
        discipline_id or None,
        rank_id or None,
        notes=True,
    )
    db.commit()  # persist lazily created defaults
    return page.render("regalia/_deps_fragment.html", deps=deps)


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
    profile = None if in_cabinet(ctx) else f"/athletes/{athlete.id}"
    href = profile and f"{profile}#regalia"
    titles_href = profile and f"{profile}#achievements"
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
                    ttl.awarded_on,
                    "title",
                    ttl.name,
                    ttl.issuer or "",
                    "trophy",
                    "amber",
                    titles_href,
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
    anchor="achievements",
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


__all__ = ["achievements_context", "api", "header_badges", "profile_context", "timeline", "web"]
