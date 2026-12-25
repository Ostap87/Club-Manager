"""Discounts: the settings page (rules, people joined by hand, the families found), the
part of the membership form with the offer, and their JSON API."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms, SettingsDep
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.rbac.service import PermissionService
from app.core.tenancy import NotFound
from app.core.web.release import ReleasingRoute
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.membership import discounts, domain
from app.modules.membership.discounts import DiscountService, GroupService, Offer, RuleService
from app.modules.membership.family_discount import FamilyDiscountService, shown_in_settings
from app.modules.membership.models import DiscountBasis, DiscountGroup, DiscountKind, DiscountRule
from app.modules.membership.schemas import (
    DiscountGroupIn,
    DiscountGroupOut,
    DiscountOfferOut,
    DiscountPerson,
    DiscountRuleIn,
    DiscountRuleOut,
    FamilyDiscountIn,
    FamilyDiscountOut,
)
from app.modules.membership.service import MEMBERSHIP, MembershipService, PlanService, parse_date

web = APIRouter(include_in_schema=False, route_class=ReleasingRoute)
api = APIRouter(prefix="/membership/discounts", tags=["membership"], route_class=ReleasingRoute)

PAGE = "/admin/membership-discounts"
TAB = "membership_discounts"


# ---- the offer in the membership form -------------------------------------------------------


def form_offer(svc: MembershipService, values: dict[str, Any]) -> Offer | None:
    """The offer for what is typed in the form so far; None while the athlete, the plan,
    the start or the price is not there yet (the form says what is wrong when saved)."""
    plans = svc.plans.all(active_only=True)
    plan_id = str(values.get("plan_id") or (plans[0].id if plans else ""))
    plan = next((p for p in plans if p.id == plan_id), None)
    start = parse_date(values.get("start_date")) or svc.ctx.today()
    if plan is None or not values.get("athlete_id"):
        return None
    try:
        athlete = svc.athlete(str(values["athlete_id"]))
    except NotFound:
        return None
    typed = values.get("base_price") or values.get("price")
    base = domain.parse_money(typed) if typed else plan.price
    if base is None or not 0 <= base <= discounts.MAX_PRICE:
        return None
    return svc.discounts.offer(athlete.id, plan, start, base)


def offer_context(offer: Offer | None, values: dict[str, Any]) -> dict[str, Any]:
    """``declined``: the person has seen this offer for this athlete and unticked it.
    ``refused`` remembers that while there is no offer for a moment (a price retyped)."""
    seen = str(values.get("discount_seen") or "")
    if seen:
        refused = "" if values.get("discount_rule_id") else seen
    else:
        refused = str(values.get("discount_refused") or "")
    declined = offer is not None and refused == offer.token
    return {
        "offer": offer,
        "declined": declined,
        "refused": refused if offer is None or declined else "",
        "money": domain.fmt_money,
        "percent": discounts.fmt_percent,
    }


@web.get("/membership/discount-offer")
def offer_fragment(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    perms.require(f"{MEMBERSHIP}.create", allow_propose=True)
    values: dict[str, Any] = dict(request.query_params)
    offer = form_offer(MembershipService(db, ctx, perms, settings.currency), values)
    return page.render("membership/_discount.html", **offer_context(offer, values))


# ---- the discount of one family (its block is on the page «Родина» of the athlete) ----------

FAMILY = "/membership/family-discount/{athlete_id}"


@web.post(FAMILY)
async def family_give(
    athlete_id: str, request: Request, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    form = await request.form()
    flash = ("success", "membership.flash.family_given")
    try:
        FamilyDiscountService(db, ctx, perms).give(athlete_id, form.get("percent"))
        db.commit()
    except ValidationFailed as exc:
        db.rollback()
        flash = ("error", exc.errors["percent"])
    return redirect(f"/athletes/{athlete_id}/family", flash=flash)


@web.post(FAMILY + "/delete")
def family_take(athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    FamilyDiscountService(db, ctx, perms).take(athlete_id)
    db.commit()
    return redirect(
        f"/athletes/{athlete_id}/family", flash=("success", "membership.flash.family_taken")
    )


# ---- settings page --------------------------------------------------------------------------


def _choosable(db: Session, ctx: ClubContext) -> list[Athlete]:
    stmt = select(Athlete).where(
        Athlete.club_id == ctx.club_id,
        Athlete.deleted_at.is_(None),
        Athlete.status != AthleteStatus.LEFT.value,
    )
    return list(db.scalars(stmt.order_by(Athlete.sort_name)))


def _settings(
    page: Page,
    db: Session,
    ctx: ClubContext,
    perms: PermissionService,
    *,
    at: str = "",
    values: dict[str, Any] | None = None,
    errors: dict[str, str] | None = None,
) -> Response:
    """``at``: the form that was refused (a rule's id, ``new-rule`` or ``new-group``);
    it is shown again with what was typed and its errors."""
    groups = GroupService(db, ctx)
    joined, given = groups.all(), groups.all(given=True)
    found = DiscountService(db, ctx, perms).found_families()
    families = [frozenset(a.id for a in f) for f in found]
    plans = PlanService(db, ctx).all()
    given, works = shown_in_settings(given, families)
    people = groups.people([*joined, *given])
    given = [g for g in given if people[g.id]]  # not of those whose cards are gone
    return page.render(
        "membership/discounts.html",
        status_code=422 if errors else 200,
        rules=RuleService(db, ctx).all(),
        plans=plans,
        plan_currencies=sorted({p.currency for p in plans}),
        groups=joined,
        given=given,
        works=works,
        people=people,
        families=found,
        athletes=_choosable(db, ctx),
        bases=[b.value for b in DiscountBasis],
        money=domain.fmt_money,
        percent=discounts.fmt_percent,
        at=at,
        v=values or {},
        errors=errors or {},
        tab=TAB,
    )


async def _rule_form(request: Request) -> dict[str, Any]:
    form = await request.form()
    values: dict[str, Any] = {
        k: v for k, v in form.items() if isinstance(v, str) and k != "csrf_token"
    }
    # The form offers a sum in each currency of the plans: ``amount:EUR``.
    values["kind"], _, currency = values.get("kind", "").partition(":")
    if currency:
        values["currency"] = currency
    values["plan_ids"] = [v for v in form.getlist("plan_ids") if isinstance(v, str)]
    values["is_active"] = values.get("is_active") == "true"
    return values


async def _group_form(request: Request) -> dict[str, Any]:
    form = await request.form()
    return {
        "name": str(form.get("name") or ""),
        "basis": str(form.get("basis") or ""),
        "athlete_ids": [v for v in form.getlist("athlete_ids") if isinstance(v, str) and v],
    }


@web.get(PAGE)
def settings_page(
    page: PageDep, _admin: AdminActor, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    return _settings(page, db, ctx, perms)


@web.post(PAGE + "/rules")
async def rule_create(
    request: Request,
    page: PageDep,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    values = await _rule_form(request)
    svc = RuleService(db, ctx)
    try:
        svc.save(svc.clean(values, settings.currency))
    except ValidationFailed as exc:
        db.rollback()
        return _settings(page, db, ctx, perms, at="new-rule", values=values, errors=exc.errors)
    db.commit()
    return redirect(PAGE, flash=("success", "membership.flash.discount_saved"))


@web.post(PAGE + "/rules/{rule_id}")
async def rule_update(
    rule_id: str,
    request: Request,
    page: PageDep,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    values = await _rule_form(request)
    svc = RuleService(db, ctx)
    rule = svc.repo.get(rule_id)
    try:
        svc.save(svc.clean(values, settings.currency, rule), rule)
    except ValidationFailed as exc:
        db.rollback()
        return _settings(page, db, ctx, perms, at=rule_id, values=values, errors=exc.errors)
    db.commit()
    return redirect(PAGE, flash=("success", "membership.flash.discount_saved"))


@web.post(PAGE + "/rules/{rule_id}/delete")
def rule_delete(rule_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx) -> Response:
    svc = RuleService(db, ctx)
    svc.delete(svc.repo.get(rule_id))
    db.commit()
    return redirect(PAGE, flash=("success", "membership.flash.discount_deleted"))


@web.post(PAGE + "/groups")
async def group_create(
    request: Request,
    page: PageDep,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
) -> Response:
    values = await _group_form(request)
    try:
        group = GroupService(db, ctx).save(values)
    except ValidationFailed as exc:
        db.rollback()
        return _settings(page, db, ctx, perms, at="new-group", values=values, errors=exc.errors)
    db.commit()
    return redirect(f"{PAGE}/groups/{group.id}", flash=("success", "membership.flash.group_saved"))


def _group_page(
    page: Page,
    db: Session,
    ctx: ClubContext,
    group: DiscountGroup,
    values: dict[str, Any] | None = None,
    errors: dict[str, str] | None = None,
) -> Response:
    people = GroupService(db, ctx).people([group])[group.id]
    inside = {a.id for a in people}
    return page.render(
        "membership/discount_group.html",
        status_code=422 if errors else 200,
        g=group,
        people=people,
        athletes=[a for a in _choosable(db, ctx) if a.id not in inside],
        bases=[b.value for b in DiscountBasis],
        v=values or {},
        errors=errors or {},
        tab=TAB,
    )


@web.get(PAGE + "/groups/{group_id}")
def group_page(
    group_id: str, page: PageDep, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> Response:
    group = GroupService(db, ctx).get(group_id)
    if group.percent is not None:  # the change log leads here too
        return redirect(f"{PAGE}#given-h")
    return _group_page(page, db, ctx, group)


@web.post(PAGE + "/groups/{group_id}")
async def group_update(
    group_id: str,
    request: Request,
    page: PageDep,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
) -> Response:
    values = await _group_form(request)
    svc = GroupService(db, ctx)
    group = svc.get(group_id)
    try:
        svc.save(values, group)
    except ValidationFailed as exc:
        db.rollback()
        return _group_page(page, db, ctx, svc.get(group_id), values, exc.errors)
    db.commit()
    return redirect(f"{PAGE}/groups/{group_id}", flash=("success", "membership.flash.group_saved"))


@web.post(PAGE + "/groups/{group_id}/delete")
def group_delete(group_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx) -> Response:
    svc = GroupService(db, ctx)
    group = svc.get(group_id)
    said = "group_deleted" if group.percent is None else "family_taken"
    svc.delete(group)
    db.commit()
    return redirect(PAGE, flash=("success", f"membership.flash.{said}"))


# ---- JSON API -------------------------------------------------------------------------------


def _people_out(athletes: Iterable[Athlete]) -> list[DiscountPerson]:
    return [DiscountPerson(athlete_id=a.id, athlete_name=a.full_name) for a in athletes]


def _rule_out(r: DiscountRule) -> DiscountRuleOut:
    return DiscountRuleOut(
        id=r.id,
        name=r.name,
        basis=DiscountBasis(r.basis),
        min_people=r.min_people,
        kind=DiscountKind(r.kind),
        value=r.value,
        currency=r.currency,
        plan_ids=list(r.plan_ids),
        starts_on=r.starts_on,
        ends_on=r.ends_on,
        is_active=r.is_active,
    )


def _group_out(g: DiscountGroup, people: Iterable[Athlete]) -> DiscountGroupOut:
    return DiscountGroupOut(
        id=g.id, name=g.name, basis=DiscountBasis(g.basis), members=_people_out(people)
    )


@api.get("/offer", response_model=DiscountOfferOut | None)
def api_offer(
    athlete_id: str,
    plan_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
    start_date: str = "",
    base_price: str = "",
) -> DiscountOfferOut | None:
    """The discount a new membership would get, or null. ``start_date``: today when left
    out; ``base_price``: the plan's price. Send ``rule_id`` as ``discount_rule_id`` with
    the new membership to accept it."""
    perms.require(f"{MEMBERSHIP}.create", allow_propose=True)
    svc = MembershipService(db, ctx, perms, settings.currency)
    athlete = svc.athlete(athlete_id)
    plan = svc.plans.repo.get(plan_id)
    start = parse_date(start_date) if start_date else ctx.today()
    base = domain.parse_money(base_price) if base_price else plan.price
    errors = {}
    if start is None:
        errors["start_date"] = "membership.error.date"
    if base is None or not 0 <= base <= discounts.MAX_PRICE:
        errors["base_price"] = discounts.ERR_PRICE
    if errors:
        raise ValidationFailed(errors)
    assert start is not None and base is not None
    offer = svc.discounts.offer(athlete.id, plan, start, base)
    if offer is None:
        return None
    return DiscountOfferOut(
        rule_id=offer.rule.id,
        name=offer.rule.name,
        basis=DiscountBasis(offer.rule.basis),
        percent=offer.money.percent,
        people=offer.people,
        others=_people_out(offer.others),
        base_price=offer.money.base,
        discount_amount=offer.money.amount,
        price=offer.money.total,
        currency=offer.currency,
    )


def _family_out(svc: FamilyDiscountService, athlete_id: str) -> FamilyDiscountOut:
    panel = svc.panel(svc.athlete(athlete_id))
    if panel is None:
        return FamilyDiscountOut(percent=None, people=None, others=[])
    return FamilyDiscountOut(
        percent=panel.percent, people=panel.people, others=_people_out(panel.others)
    )


@api.get("/family/{athlete_id}", response_model=FamilyDiscountOut)
def api_family(athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> FamilyDiscountOut:
    """The discount given to the family of the athlete. All null: no family of two in the
    club, or no discount and no right to give one."""
    perms.require(f"{MEMBERSHIP}.read")
    return _family_out(FamilyDiscountService(db, ctx, perms), athlete_id)


@api.put("/family/{athlete_id}", response_model=FamilyDiscountOut)
def api_family_give(
    athlete_id: str, body: FamilyDiscountIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> FamilyDiscountOut:
    """Give the family a discount or change its percent, for the memberships issued later."""
    svc = FamilyDiscountService(db, ctx, perms)
    svc.give(athlete_id, body.percent)
    db.commit()
    return _family_out(svc, athlete_id)


@api.delete("/family/{athlete_id}", status_code=204)
def api_family_take(athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    FamilyDiscountService(db, ctx, perms).take(athlete_id)
    db.commit()
    return Response(status_code=204)


@api.get("/rules", response_model=list[DiscountRuleOut])
def api_rules(_admin: AdminActor, db: DbSession, ctx: ClubCtx) -> list[DiscountRuleOut]:
    return [_rule_out(r) for r in RuleService(db, ctx).all()]


@api.post("/rules", status_code=201, response_model=DiscountRuleOut)
def api_rule_create(
    body: DiscountRuleIn, _admin: AdminActor, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> DiscountRuleOut:
    svc = RuleService(db, ctx)
    rule = svc.save(svc.clean(body.model_dump(mode="json"), settings.currency))
    db.commit()
    return _rule_out(rule)


@api.put("/rules/{rule_id}", response_model=DiscountRuleOut)
def api_rule_update(
    rule_id: str,
    body: DiscountRuleIn,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
) -> DiscountRuleOut:
    """Replace a rule. Memberships issued before keep the discount they have."""
    svc = RuleService(db, ctx)
    rule = svc.repo.get(rule_id)
    svc.save(svc.clean(body.model_dump(mode="json"), settings.currency, rule), rule)
    db.commit()
    return _rule_out(rule)


@api.delete("/rules/{rule_id}", status_code=204)
def api_rule_delete(rule_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx) -> Response:
    svc = RuleService(db, ctx)
    svc.delete(svc.repo.get(rule_id))
    db.commit()
    return Response(status_code=204)


@api.get("/families", response_model=list[list[DiscountPerson]])
def api_families(
    _admin: AdminActor, db: DbSession, ctx: ClubCtx, perms: Perms
) -> list[list[DiscountPerson]]:
    """The families the program knows: by the parents' contacts, by the cabinet accounts
    and joined by hand."""
    return [_people_out(f) for f in DiscountService(db, ctx, perms).found_families()]


@api.get("/groups", response_model=list[DiscountGroupOut])
def api_groups(_admin: AdminActor, db: DbSession, ctx: ClubCtx) -> list[DiscountGroupOut]:
    svc = GroupService(db, ctx)
    groups = svc.all()
    people = svc.people(groups)
    return [_group_out(g, people[g.id]) for g in groups]


@api.post("/groups", status_code=201, response_model=DiscountGroupOut)
def api_group_create(
    body: DiscountGroupIn, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> DiscountGroupOut:
    svc = GroupService(db, ctx)
    group = svc.save(body.model_dump(mode="json"))
    db.commit()
    return _group_out(group, svc.people([group])[group.id])


@api.put("/groups/{group_id}", response_model=DiscountGroupOut)
def api_group_update(
    group_id: str, body: DiscountGroupIn, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> DiscountGroupOut:
    svc = GroupService(db, ctx)
    group = svc.save(body.model_dump(mode="json"), svc.get(group_id))
    db.commit()
    return _group_out(group, svc.people([group])[group.id])


@api.delete("/groups/{group_id}", status_code=204)
def api_group_delete(group_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx) -> Response:
    svc = GroupService(db, ctx)
    svc.delete(svc.get(group_id))
    db.commit()
    return Response(status_code=204)
