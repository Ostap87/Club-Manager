"""Grading readiness page ("/grading"), its thresholds form and API."""

from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import Response

from app.core.auth.deps import ClubCtx, DbSession, Perms
from app.core.errors import ValidationFailed
from app.core.filters import QUICK, Field, Option, multi_params
from app.core.rbac.permissions import Decision
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.athletes.filters import PeopleBar, club_field, people_bar
from app.modules.athletes.service import CORE, MemberClubService
from app.modules.regalia.grading import STATES, GradingService, Row, Rules
from app.modules.regalia.schemas import GradingRowOut, GradingRulesIn, GradingRulesOut
from app.modules.regalia.service import REGALIA
from app.modules.sport.models import Rank
from app.modules.sport.service import SCALES

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["regalia"])

SHOW = (*STATES, "all")
TONES = {"ready": "badge-success", "soon": "badge-warning", "early": "badge-muted"}


def _bar(page: Any, db: Any, ctx: Any, svc: GradingService) -> PeopleBar:
    t = page.t
    params = multi_params(page.request.query_params.multi_items())
    fields = club_field(MemberClubService(db, ctx).visible(), t, params)
    if worn := svc.worn_belts():
        several = len({r.scale for r in worn}) > 1  # «Білий» of the adults and of the children

        def name(r: Rank) -> str:
            scale = t.gettext(f"sport.scale.{r.scale}") if r.scale in SCALES else r.scale
            return f"{r.label} ({scale})" if several else str(r.label)

        belts = tuple(Option(r.id, name(r)) for r in worn)
        label = t.gettext("regalia.grading.col.now")
        fields.append(Field("belt", label, "choice", belts, place=QUICK))
    # The belt worn now is a filter of the list itself.
    return people_bar(
        db, ctx, svc.perms, t, page.request, "grading", "/grading", fields, skip=("rank",)
    )


def _page(
    page: Any,
    db: Any,
    ctx: Any,
    svc: GradingService,
    show: str,
    errors: dict[str, str],
    values: dict[str, Any] | None = None,
) -> Response:
    people = _bar(page, db, ctx, svc)
    bar = people.bar
    data = svc.readiness(
        ctx.today(),
        member_club_id=bar.one("club"),
        rank_id=bar.one("belt"),
        narrow=people.ids,
    )
    if show not in SHOW:  # the page opens on those who are ready, when there are any
        show = "ready" if data.counts["ready"] else "all"
    bar.keep = [("show", show)]
    if show != "all":
        data.rows = [r for r in data.rows if r.state == show]
    pager = people.paginate(data.rows)
    data.rows = list(pager.rows)
    return page.render(  # type: ignore[no-any-return]
        "regalia/grading.html",
        status_code=422 if errors else 200,
        data=data,
        pager=pager,
        show=show,
        tabs=SHOW,
        total=sum(data.counts.values()),
        tones=TONES,
        bar=bar,
        many_clubs=len(MemberClubService(db, ctx).visible()) > 1,
        rules=svc.rules(),
        belts=svc.belts(),
        known_scales=SCALES,
        can_edit=svc.can_edit(),
        can_add_athlete=svc.perms.decision(f"{CORE}.create") != Decision.DENY,
        errors=errors,
        v=values,
    )


@web.get("/grading")
def grading_page(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    show: str = "",
) -> Response:
    perms.require(f"{REGALIA}.read")
    return _page(page, db, ctx, GradingService(db, ctx, perms), show, {})


@web.post("/grading/rules")
async def grading_rules_save(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{REGALIA}.read")
    svc = GradingService(db, ctx, perms)
    form = await request.form()
    raw = {k: str(v) for k, v in form.items() if isinstance(v, str)}
    try:
        svc.save_rules(raw)
    except ValidationFailed as exc:
        db.rollback()
        return _page(page, db, ctx, svc, "all", exc.errors, raw)
    db.commit()
    return redirect("/grading?show=all", flash=("success", "regalia.grading.rules_saved"))


# ---- API --------------------------------------------------------------------------------


def _row_out(r: Row) -> GradingRowOut:
    return GradingRowOut(
        athlete_id=r.athlete.id,
        athlete_name=r.athlete.full_name,
        rank_id=r.current.rank.id,
        rank=r.current.rank.name,
        stripes=r.current.stripes,
        belt_since=r.current.since,
        last_promotion=r.current.award.awarded_on,
        next_kind=r.step.kind,
        next_rank_id=r.step.rank.id,
        next_rank=r.step.rank.name,
        next_stripes=r.step.stripes,
        counted_from=r.step.since,
        months=r.step.months,
        months_needed=r.step.need.months,
        trainings=r.step.trainings,
        trainings_needed=r.step.need.trainings,
        state=r.state,
    )


def _rules_out(svc: GradingService, rules: Rules) -> GradingRulesOut:
    return GradingRulesOut(
        stripe_months=rules.stripe.months,
        stripe_trainings=rules.stripe.trainings,
        belt_months=rules.belt.months,
        belt_trainings=rules.belt.trainings,
        belts=[
            {
                "rank_id": rank.id,
                "rank": rank.name,
                "scale": scale,
                "months": rules.belt_for(rank.id).months,
                "trainings": rules.belt_for(rank.id).trainings,
                "own": rank.id in rules.by_rank,
            }
            for scale, ranks in svc.belts().items()
            for rank in ranks
        ],
    )


@api.get("/grading", response_model=list[GradingRowOut])
def api_grading(
    db: DbSession, ctx: ClubCtx, perms: Perms, show: str = "all", club: str = ""
) -> list[GradingRowOut]:
    """Active athletes with a belt and their next promotion, the readiest first.
    ``show``: ``ready``, ``soon``, ``early`` or ``all``; ``club``: a member club id."""
    perms.require(f"{REGALIA}.read")
    svc = GradingService(db, ctx, perms)
    club_id = club if club in {c.id for c in MemberClubService(db, ctx).visible()} else ""
    data = svc.readiness(ctx.today(), show=show, member_club_id=club_id)
    return [_row_out(r) for r in data.rows]


@api.get("/grading/rules", response_model=GradingRulesOut)
def api_grading_rules(db: DbSession, ctx: ClubCtx, perms: Perms) -> GradingRulesOut:
    perms.require(f"{REGALIA}.read")
    svc = GradingService(db, ctx, perms)
    return _rules_out(svc, svc.rules())


@api.put("/grading/rules", response_model=GradingRulesOut)
def api_grading_rules_save(
    body: GradingRulesIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> GradingRulesOut:
    """Replace the thresholds. A value left out falls back: common ones to the built-in
    default, a belt's own to the common rule. Needs write access to regalia."""
    perms.require(f"{REGALIA}.read")
    svc = GradingService(db, ctx, perms)
    known = {rank.id for ranks in svc.belts().values() for rank in ranks}
    if any(b.rank_id not in known for b in body.belts):
        raise ValidationFailed({"belts": "regalia.grading.error.rank"})
    raw: dict[str, Any] = body.model_dump(exclude={"belts"})
    for b in body.belts:
        raw[f"months_{b.rank_id}"] = b.months
        raw[f"trainings_{b.rank_id}"] = b.trainings
    svc.save_rules(raw)
    db.commit()
    return _rules_out(svc, svc.rules())
