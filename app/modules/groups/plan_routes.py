"""Plans of the week ("/schedule/plans") and their API."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from urllib.parse import urlencode

from fastapi import Request
from fastapi.responses import Response

from app.core.auth.deps import ClubCtx, DbSession, Perms
from app.core.errors import ValidationFailed
from app.core.filters import QUICK, FilterBar, multi_params
from app.core.tenancy import NotFound
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.groups.filters import matching, mine_field, only, quick_fields
from app.modules.groups.models import TrainingGroup, TrainingPlan
from app.modules.groups.plans import PLAN, PlanService
from app.modules.groups.schemas import TrainingPlanIn, TrainingPlanOut
from app.modules.groups.service import (
    GROUP,
    in_range,
    monday_of,
    slot_summary,
    week_or_today,
)

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["groups"])

# What the forms of the page carry, so the filters are still there after a save.
FILTERS = ("club", "coach", "discipline", "mine", "plan")


def _day(raw: str | None) -> date | None:
    try:
        return date.fromisoformat(raw or "")
    except ValueError:
        return None


def _api_week(week: date | None, today: date) -> date:
    if week is not None and not in_range(week):
        raise ValidationFailed({"week": "groups.error.week"})
    return monday_of(week or today)


def _require(perms: Any, action: str = "read") -> None:
    """Plans belong to groups: both are needed to read, the plan level to write."""
    perms.require(f"{GROUP}.read")
    perms.require(f"{PLAN}.{action}")


def _page(
    page: Any,
    svc: PlanService,
    monday: date,
    params: dict[str, list[str]],
    errors: dict[str, str] | None = None,
    failed: tuple[str, dict[str, str]] | None = None,
) -> Response:
    today = svc.ctx.today()
    everything = svc.groups.groups()
    plans = svc.for_week(monday, everything)
    fields = quick_fields(svc.groups, everything, page.t, params)
    if svc.groups.leads_any():
        fields.append(mine_field(page.t))
    if everything:
        label = page.t.gettext("groups.filter.plan")
        nothing = page.t.gettext("groups.filter.plan_none")
        fields.append(only("plan", label, nothing, QUICK, "none"))
    keep = [("week", monday.isoformat())]
    bar = FilterBar("plans", "/schedule/plans", fields, params, page.t, keep=keep)
    groups = matching(svc.groups, bar, everything)
    if bar.one("plan"):
        # A refused text stays on the page, whatever has been written meanwhile.
        kept = failed[0] if failed else ""
        groups = [g for g in groups if g.id not in plans or g.id == kept]
    slots = svc.groups.slots(groups, today)
    return page.render(  # type: ignore[no-any-return]
        "groups/plans.html",
        status_code=422 if errors else 200,
        groups=groups,
        plans=plans,
        earlier=svc.earlier(monday, groups) if svc.can_write() else {},
        summary={g.id: slot_summary(s for s in slots if s.group_id == g.id) for g in groups},
        coaches=svc.groups.coach_names(groups),
        club_labels={c.id: c.label for c in svc.groups.clubs()} if not bar.one("club") else {},
        monday=monday,
        sunday=monday + timedelta(days=6),
        prev=(monday - timedelta(days=7)).isoformat(),
        next=(monday + timedelta(days=7)).isoformat(),
        this_week=monday == monday_of(today),
        bar=bar,
        can_write=svc.can_write(),
        can_create_group=svc.groups.can_write(),
        errors=errors or {},
        failed=failed,
    )


@web.get("/schedule/plans")
def plans_page(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms, week: str = ""
) -> Response:
    _require(perms)
    svc = PlanService(db, ctx, perms)
    params = multi_params(request.query_params.multi_items())
    return _page(page, svc, week_or_today(_day(week), ctx.today()), params)


def _back(group: TrainingGroup, monday: date, form: Any) -> str:
    query = {"week": monday.isoformat()}
    query.update({k: str(form.get(k)) for k in FILTERS if form.get(k)})
    return f"/schedule/plans?{urlencode(query)}#plan-{group.id}"


@web.post("/schedule/plans/{group_id}")
async def plan_save(
    group_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    _require(perms, "update")
    svc = PlanService(db, ctx, perms)
    group = svc.groups.get(group_id)
    form = await request.form()
    monday = week_or_today(_day(str(form.get("week") or "")), ctx.today())
    raw = {k: str(form.get(k) or "") for k in ("theme", "content")}
    try:
        svc.save(group, monday, raw)
    except ValidationFailed as exc:
        db.rollback()
        params = {k: [str(form.get(k) or "")] for k in FILTERS}
        return _page(page, svc, monday, params, exc.errors, (group.id, raw))
    db.commit()
    return redirect(_back(group, monday, form), flash=("success", "groups.plan.flash.saved"))


@web.post("/schedule/plans/{group_id}/copy")
async def plan_copy(
    group_id: str, request: Request, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    _require(perms, "update")
    svc = PlanService(db, ctx, perms)
    group = svc.groups.get(group_id)
    form = await request.form()
    monday = week_or_today(_day(str(form.get("week") or "")), ctx.today())
    try:
        svc.copy_earlier(group, monday)
    except ValidationFailed as exc:
        db.rollback()
        return redirect(
            _back(group, monday, form), flash=("error", next(iter(exc.errors.values())))
        )
    db.commit()
    return redirect(_back(group, monday, form), flash=("success", "groups.plan.flash.copied"))


# ---- API ------------------------------------------------------------------------------


def _out(group: TrainingGroup, plan: TrainingPlan) -> TrainingPlanOut:
    return TrainingPlanOut(
        group_id=group.id,
        group_name=group.name,
        week_start=plan.week_start,
        theme=plan.theme,
        content=plan.content,
    )


@api.get("/plans", response_model=list[TrainingPlanOut])
def api_plans(
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    week: date | None = None,
    club: str = "",
    mine: bool = False,
) -> list[TrainingPlanOut]:
    """What the groups work on in one week. ``week``: any date of that week, default:
    today; ``club``: a member club id; ``mine``: only the caller's own groups (those he
    coaches or is the responsible person of). Groups without a plan are left out."""
    _require(perms)
    monday = _api_week(week, ctx.today())
    svc = PlanService(db, ctx, perms)
    club_id = club if club in {c.id for c in svc.groups.clubs()} else ""
    groups = svc.groups.groups(member_club_id=club_id, mine=mine)
    plans = svc.for_week(monday, groups)
    return [_out(g, plans[g.id]) for g in groups if g.id in plans]


@api.get("/groups/{group_id}/plan", response_model=TrainingPlanOut)
def api_plan(
    group_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, week: date | None = None
) -> TrainingPlanOut:
    _require(perms)
    svc = PlanService(db, ctx, perms)
    group = svc.groups.get(group_id)
    plan = svc.get(group, _api_week(week, ctx.today()))
    if plan is None:
        raise NotFound(f"TrainingPlan {group_id}")
    return _out(group, plan)


@api.put("/groups/{group_id}/plan", response_model=TrainingPlanOut)
def api_plan_save(
    group_id: str, body: TrainingPlanIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> TrainingPlanOut:
    """Replace the plan of the week of ``week`` (default: this week): a field left out
    becomes empty. The theme takes up to 200 characters, the details up to 4000. An
    empty theme with empty details clears the week; the answer then has both empty and
    ``GET`` answers 404 until a plan is written again. A switched-off group takes no
    new plans."""
    _require(perms, "update")
    svc = PlanService(db, ctx, perms)
    group = svc.groups.get(group_id)
    monday = _api_week(body.week, ctx.today())
    plan = svc.save(group, monday, body.model_dump(exclude={"week"}))
    db.commit()
    if plan is None:
        return TrainingPlanOut(
            group_id=group.id, group_name=group.name, week_start=monday, theme="", content=None
        )
    return _out(group, plan)
