"""Membership web pages (list, form, detail with its freeze periods, plans admin tab)
and JSON API."""

from __future__ import annotations

import base64
import json
import re
from datetime import date
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from app.core.auth.confirm import Confirmed
from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms, SettingsDep, safe_next
from app.core.config import Settings
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.filters import QUICK, Field, FilterBar, Option, multi_params
from app.core.i18n import Translator
from app.core.models import Role
from app.core.modules.registry import ModuleAccess
from app.core.money import CURRENCIES
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionService
from app.core.tenancy import NotFound
from app.core.ui import hidden_ui
from app.core.web.paging import paginate
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes.extensions import TrainingVisit
from app.modules.athletes.filters import PERSON, athlete_filters, search_placeholder
from app.modules.athletes.models import AthleteStatus
from app.modules.athletes.training import may_read_visits
from app.modules.membership import (
    discount_routes,
    discounts,
    domain,
    freezes,
    payment_routes,
    summary,
    trainings,
)
from app.modules.membership.freezes import FreezeRefused, FreezeResult, FreezeService, Period
from app.modules.membership.models import (
    Membership,
    MembershipPlan,
    Payment,
    PaymentMethod,
)
from app.modules.membership.payment_details import RIGHT, PaymentDetailsService
from app.modules.membership.schemas import (
    FreezeIn,
    FreezeOut,
    MembershipIn,
    MembershipOut,
    PaymentIn,
    PaymentOut,
    PlanIn,
    PlanOut,
    ProposalOut,
    SummaryOut,
)
from app.modules.membership.service import (
    MEMBERSHIP,
    METHODS,
    PAYMENT,
    SESSIONS_TAB,
    TABS,
    Debt,
    MembershipService,
    PlanService,
    Question,
    SaveResult,
    debts_by_athlete,
    money_text,
    totals,
)
from app.modules.membership.trainings import Usage

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/membership", tags=["membership"])


def _svc(db: Any, ctx: ClubContext, perms: PermissionService, currency: str) -> MembershipService:
    return MembershipService(db, ctx, perms, currency)


def _form(form: Any) -> dict[str, Any]:
    return {k: v for k, v in form.items() if isinstance(v, str) and k != "csrf_token"}


def _caps(perms: PermissionService) -> dict[str, Any]:
    return {
        "can_create": perms.decision(f"{MEMBERSHIP}.create") != Decision.DENY,
        "can_update": perms.decision(f"{MEMBERSHIP}.update") != Decision.DENY,
        "will_propose": perms.decision(f"{MEMBERSHIP}.create") == Decision.PROPOSE,
        "update_proposes": perms.decision(f"{MEMBERSHIP}.update") == Decision.PROPOSE,
        "can_pay_read": perms.can_read(PAYMENT),
        "can_pay": perms.can(f"{PAYMENT}.create"),
    }


# ---- a refused payment: the dialog opens again with what was typed ------------------------
#
# The payment dialog posts from the list or the detail page and the answer redirects back
# there (``next``). When that is a membership page, a refused payment takes its values and
# errors along in a short-lived cookie of those pages instead of the error flash; the page
# that comes next opens that membership's dialog again with them and drops the cookie. A page
# that cannot show that dialog (the row is not on the list, the membership was deleted)
# shows the error as the flash instead, so it is never lost. The cookie only ever goes back
# to the browser that typed it, and it is read as data: known fields, short strings, error
# keys of this module.

PAY_COOKIE = "scm_pay"
PAY_COOKIE_PATH = "/membership"
PAY_COOKIE_MAX = 3800  # bytes of the encoded state; a browser keeps about 4096 per cookie
# ``confirm``: the token of a question the dialog asks (a sum above the debt, a payment
# that is already there); saving the dialog again sends it back as the answer.
_PAY_FIELDS = {"amount": 32, "paid_on": 10, "method": 32, "note": 300, "confirm": 32}
_PAY_ERROR = re.compile(r"membership\.error\.[a-z_]+")


def _reads_pay_state(url: str, membership_id: str) -> bool:
    """Only the list and that membership's page read the state; any other page would
    leave it unread (the error lost, the dialog popping up later)."""
    path = url.split("?", 1)[0].split("#", 1)[0]
    return path in (PAY_COOKIE_PATH, f"{PAY_COOKIE_PATH}/{membership_id}")


def _refused_payment(
    back: str,
    membership_id: str,
    values: dict[str, Any],
    errors: dict[str, str],
    settings: Settings,
) -> Response:
    """The redirect after a refused payment: the state for the dialog, or the error flash
    when the state cannot go along (another page, too big for a cookie)."""
    first = next(iter(errors.values()))
    state = {
        "id": membership_id,
        "v": {k: str(values.get(k) or "")[:n] for k, n in _PAY_FIELDS.items()},
        "e": {k: v for k, v in errors.items() if k in _PAY_FIELDS or k == "_"},
        "f": first,
    }
    raw = base64.urlsafe_b64encode(json.dumps(state, ensure_ascii=False).encode()).decode()
    if not _reads_pay_state(back, membership_id) or len(raw) > PAY_COOKIE_MAX:
        return redirect(back, flash=("error", first))
    response = redirect(back)
    response.set_cookie(
        PAY_COOKIE,
        raw,
        max_age=60,
        path=PAY_COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=settings.secure_cookies,
    )
    return response


def _pay_state(request: Request) -> dict[str, Any] | None:
    raw = request.cookies.get(PAY_COOKIE)
    if not raw or len(raw) > 4096:
        return None
    try:
        state = json.loads(base64.urlsafe_b64decode(raw.encode()))
    except ValueError:
        return None
    if not isinstance(state, dict) or not isinstance(state.get("id"), str):
        return None
    values, errors, first = state.get("v"), state.get("e"), state.get("f")
    if not isinstance(values, dict) or not isinstance(errors, dict):
        return None
    return {
        "id": state["id"],
        "values": {k: str(values.get(k) or "")[:n] for k, n in _PAY_FIELDS.items()},
        "errors": {
            k: v
            for k, v in errors.items()
            if (k in _PAY_FIELDS or k == "_") and isinstance(v, str) and _PAY_ERROR.fullmatch(v)
        },
        "flash": first if isinstance(first, str) and _PAY_ERROR.fullmatch(first) else None,
    }


def _pay_extras(page: Page, state: dict[str, Any] | None, shown: bool) -> dict[str, Any]:
    """What a page adds for a refused payment: the state when it shows that membership's
    dialog, else the error as the flash (when there is one)."""
    if state is None:
        return {}
    if shown:
        return {"pay_state": state}
    if state["flash"]:
        return {"flash": {"level": "error", "message": page.t.gettext(state["flash"])}}
    return {}


def _with_pay_state(request: Request, response: Response) -> Response:
    if PAY_COOKIE in request.cookies:
        response.delete_cookie(PAY_COOKIE, path=PAY_COOKIE_PATH)
    return response


# ---- interface elements the administrator can hide (Settings -> Interface) -----

DEBTORS_TAB = "debtors"
UI_TAB = "ui:membership.tab."  # + tab name; "active" always stays
UI_FILTER_CLUB = "ui:membership.filter.club"
UI_FILTER_PLAN = "ui:membership.filter.plan"


def visible_tabs(
    hidden: frozenset[str], sessions: bool = True, *, payments: bool
) -> tuple[str, ...]:
    """The tabs offered to the viewer. ``sessions``: the club counts trainings (without
    it there is nothing to be used up, so that tab is not offered). ``payments``: the
    viewer may read payments; who owes is itself about money."""
    return tuple(
        t
        for t in TABS
        if (t == "active" or UI_TAB + t not in hidden)
        and (sessions or t != SESSIONS_TAB)
        and (payments or t != DEBTORS_TAB)
    )


def _require_tab(perms: PermissionService, tab: str | None) -> None:
    """The list of those who owe, asked for by its address, needs the right to payments."""
    if tab == DEBTORS_TAB:
        perms.require(f"{PAYMENT}.read")


def _visible_filters(hidden: frozenset[str], club: str, plan: str) -> tuple[str, str]:
    """A hidden filter filters nothing, also when its parameter is passed by hand."""
    return (
        "" if UI_FILTER_CLUB in hidden else club,
        "" if UI_FILTER_PLAN in hidden else plan,
    )


# ---- web: list --------------------------------------------------------------------------

ACTION_STATUSES = ("expiring", "expired", "used_up")  # the row offers the next membership


def _list_fields(
    svc: MembershipService, hidden: frozenset[str], t: Translator, *, in_club: bool = False
) -> list[Field]:
    """What the list itself is filtered by: the club, the plan, the last day. The rest
    are the filters of people. A single club is no choice, but an address that names it
    (``in_club``) keeps its filter."""
    clubs, plans = svc.clubs(), svc.plans.all()
    fields = []
    if (len(clubs) > 1 or in_club) and UI_FILTER_CLUB not in hidden:
        options = tuple(Option(c.id, c.label, c.color) for c in clubs)
        label = t.gettext("membership.filter.club")
        fields.append(
            Field(
                "club",
                label,
                "choice",
                options,
                place=QUICK,
                everything=t.gettext("membership.filter.all_clubs"),
            )
        )
    if plans and UI_FILTER_PLAN not in hidden:
        options = tuple(Option(p.id, p.name) for p in plans)
        label = t.gettext("membership.field.plan_id")
        fields.append(
            Field(
                "plan",
                label,
                "choice",
                options,
                place=QUICK,
                everything=t.gettext("membership.filter.all_plans"),
            )
        )
    label = t.gettext("membership.field.end_date")
    fields.append(Field("ends", label, "dates", place="money"))
    return fields


@web.get("/membership")
def list_page(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    perms.require(f"{MEMBERSHIP}.read")
    svc = _svc(db, ctx, perms, settings.currency)
    q = request.query_params
    params = multi_params(q.multi_items())
    hidden = hidden_ui(db, ctx.actor)
    has_sessions = svc.has_sessions()
    _require_tab(perms, q.get("tab"))
    tabs = visible_tabs(hidden, has_sessions, payments=perms.can_read(PAYMENT))
    tab = str(q.get("tab")) if q.get("tab") in tabs else "active"
    today = page.today()
    people = athlete_filters(db, ctx, perms, page.t, params, own=PERSON, skip=("membership_state",))
    bar = FilterBar(
        "membership",
        "/membership",
        [*_list_fields(svc, hidden, page.t, in_club=bool(q.get("club"))), *people.fields],
        params,
        page.t,
        placeholder=page.t.gettext(search_placeholder(perms)),
        keep=[("tab", tab)],
    )
    rows = svc.rows(
        today,
        tab=tab,
        member_club_id=bar.one("club"),
        plan_id=bar.one("plan"),
        narrow=people.ids(people.read(params), bar.q),
    )
    first, last = bar.days("ends")
    rows = [r for r in rows if (first or r.ends) <= r.ends <= (last or r.ends)]
    caps = _caps(perms)
    # What needs an action stands first; inside, by the last day as before.
    rows.sort(key=lambda r: not (r.status in ACTION_STATUSES or (caps["can_pay_read"] and r.owes)))
    state = _pay_state(request)
    pager = paginate(
        rows,
        q.get("page"),
        "/membership",
        [("tab", tab), *bar.filter_params()],
    )
    rows = list(pager.rows)
    shown = bool(state and caps["can_pay"]) and any(
        r.membership.id == state["id"] and r.debt > 0 for r in rows
    )
    response = page.render(
        "membership/list.html",
        rows=rows,
        pager=pager,
        bar=bar,
        total=pager.total,
        has_sessions=has_sessions,
        tab=tab,
        tabs=tabs,
        badge=domain.STATUS_BADGE,
        money=domain.fmt_money,
        methods=METHODS,
        today=today,
        # Parents pay by the details in the cabinet: invite to enter them while there are none.
        no_pay_details=perms.can(RIGHT)
        and all(
            ModuleAccess(db, ctx.club_id).is_enabled(m, Role.ATHLETE)
            for m in ("portal", "membership")
        )
        and PaymentDetailsService(db, ctx).missing(),
        pay_details_url=payment_routes.PAGE if ctx.actor.is_admin else payment_routes.STAFF_PAGE,
        **caps,
        **_pay_extras(page, state, shown),
    )
    return _with_pay_state(request, response)


# ---- web: create / renew ----------------------------------------------------------------


def _person_debts(
    svc: MembershipService, perms: PermissionService, athlete_id: str, but: str = ""
) -> list[Debt]:
    """What the athlete owes for the live memberships (``but``: except this one), for a
    viewer who may read payments."""
    if not perms.can_read(PAYMENT):
        return []
    found = debts_by_athlete(svc.history(athlete_id)).get(athlete_id, [])
    return [d for d in found if d[0].id != but]


def _question(exc: ValidationFailed) -> Question | None:
    return exc if isinstance(exc, Question) else None


def _form_page(
    page: Page,
    svc: MembershipService,
    perms: PermissionService,
    values: dict[str, Any],
    errors: dict[str, str] | None = None,
    m: Membership | None = None,
    status: int = 200,
    question: Question | None = None,
) -> Response:
    """``question``: the form was valid but asks first (the athlete has a membership
    for these days): it is shown with the other membership named, and saving again
    answers it."""
    athlete = None
    aid = m.athlete_id if m else values.get("athlete_id")
    if aid:
        try:
            athlete = svc.athlete(str(aid))
        except NotFound:
            athlete = None
    owed = _person_debts(svc, perms, athlete.id) if athlete is not None else []
    return page.render(
        "membership/form.html",
        status_code=status,
        v=values,
        errors=errors or {},
        m=m,
        athlete=athlete,
        # What the person still owes for the memberships there are: seen before the
        # next one is issued.
        old_debts=owed,
        old_debt_text=money_text(totals(owed), svc.currency),
        question=question,
        athletes=svc.choosable_athletes() if athlete is None else [],
        plans=svc.plans.all(active_only=True),
        **discount_routes.offer_context(discount_routes.form_offer(svc, values), values),
        **_caps(perms),
    )


@web.get("/membership/new")
def new_page(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    perms.require(f"{MEMBERSHIP}.create", allow_propose=True)
    svc = _svc(db, ctx, perms, settings.currency)
    q = request.query_params
    values: dict[str, Any] = {"athlete_id": q.get("athlete") or ""}
    if q.get("renew"):
        values = svc.renew_defaults(svc.get(q["renew"]), page.today())
    else:
        values["start_date"] = page.today().isoformat()
    return _form_page(page, svc, perms, values)


@web.post("/membership/new")
async def new_save(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    svc = _svc(db, ctx, perms, settings.currency)
    values = _form(await request.form())
    raw = dict(values)
    if raw.get("discount_rule_id") and "price" in raw:
        raw["base_price"] = raw.pop("price")  # the form asks for the price before it
    try:
        result = svc.save(raw, None, confirm=str(raw.pop("confirm", "")))
    except ValidationFailed as exc:
        db.rollback()
        errors = {("price" if k == "base_price" else k): v for k, v in exc.errors.items()}
        return _form_page(page, svc, perms, values, errors, status=422, question=_question(exc))
    db.commit()
    if result.change:
        return redirect(
            f"/athletes/{values.get('athlete_id')}", flash=("info", "membership.flash.proposed")
        )
    assert result.membership is not None
    return redirect(
        f"/membership/{result.membership.id}", flash=("success", "membership.flash.saved")
    )


# ---- web: detail / edit / payments -------------------------------------------------------


def _used_trainings(
    svc: MembershipService, perms: PermissionService, usage: Usage | None
) -> list[dict[str, Any]] | None:
    """The single trainings a membership was charged with, for a viewer who may read
    trainings; None for everybody else (they see the numbers only). A coach gets the
    label and the link of the trainings of the coach's member clubs (switched-off ones
    too: their history stays readable) and the date alone of the others; an
    administrator gets them all. A private training is named to administrators and to
    the coach who held it; who may read private trainings only gets those of their own."""
    if usage is None or not usage.counted:
        return None
    group = may_read_visits(svc.session, svc.ctx, perms)
    private = may_read_visits(svc.session, svc.ctx, perms, private=True)
    if not group and not private:
        return None
    actor = svc.ctx.actor
    own = None if actor.is_admin else svc.member_clubs.coach_clubs(actor.user_id)

    def named(visit: TrainingVisit) -> bool:
        if visit.private:
            return private and (own is None or visit.coach_user_id == actor.user_id)
        return own is None or visit.member_club_id in own

    return [
        {
            "on": x.visit.on,
            "label": x.visit.label if named(x.visit) else "",
            "href": x.visit.href if named(x.visit) else "",
            "over": x.over,
        }
        for x in usage.taken
        if group or named(x.visit)
    ]


def _detail(
    page: Page,
    svc: MembershipService,
    perms: PermissionService,
    m: Membership,
    errors: dict[str, str] | None = None,
    status: int = 200,
    values: dict[str, Any] | None = None,
    freeze_form: dict[str, Any] | None = None,
    pay_state: dict[str, Any] | None = None,
    question: Question | None = None,
) -> Response:
    """``freeze_form``: a freeze form or action that was refused, to show again with
    what was typed (``_refused``)."""
    today = page.today()
    usage = svc.usage([m]).get(m.id)
    caps = _caps(perms)
    shown = bool(
        pay_state
        and pay_state["id"] == m.id
        and caps["can_pay"]
        and caps["can_pay_read"]  # the page draws the dialog only with the payments
        and not m.deleted_at
    )
    return page.render(
        "membership/detail.html",
        status_code=status,
        m=m,
        v=values or {},
        athlete=svc.athlete(m.athlete_id),
        st=trainings.state(m, today, usage),
        fz=freezes.overview(m, today),
        freeze_on=freezes.enabled(svc.session, svc.ctx.club_id),
        freeze_form=freeze_form,
        usage=usage,
        used_trainings=_used_trainings(svc, perms, usage),
        badge=domain.STATUS_BADGE,
        paid=domain.paid(m),
        debt=domain.debt(m),
        # What the athlete owes for the other memberships: a debt is not lost from
        # sight on the page of the newer one.
        other_debts=_person_debts(svc, perms, m.athlete_id, m.id),
        question=question,
        money=domain.fmt_money,
        percent=discounts.fmt_percent,
        payments=[p for p in m.payments if p.deleted_at is None],
        plans=svc.plans.all(),
        methods=METHODS,
        errors=errors or {},
        today=today,
        **caps,
        **_pay_extras(page, pay_state, shown),
    )


# ---- web: monthly payments summary -----------------------------------------------------


def _summary(
    db: Any, ctx: ClubContext, perms: PermissionService, settings: Any, page: Page, month: str
) -> summary.Summary:
    # Plans, periods and prices are membership data: payment access alone is not enough.
    perms.require(f"{MEMBERSHIP}.read")
    perms.require(f"{PAYMENT}.read")
    svc = _svc(db, ctx, perms, settings.currency)
    today = page.today()
    return summary.build(
        svc,
        summary.parse_month(month, today),
        today,
        page.t,
        show_debtors=UI_TAB + "debtors" not in hidden_ui(db, ctx.actor),
    )


@web.get("/membership/summary")
def summary_page(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
    month: str = "",
) -> Response:
    data = _summary(db, ctx, perms, settings, page, month)
    today = page.today()
    shown = summary.month_key(data.month)
    bar = FilterBar(
        "payments",
        "/membership/summary",
        (),
        multi_params(request.query_params.multi_items()),
        page.t,
        page.t.gettext("membership.summary.search"),
        keep=[("month", shown)],
    )
    svc = _svc(db, ctx, perms, settings.currency)
    debtors, lines = summary.search(svc, data, bar.q, page.t)
    return page.render(
        "membership/summary.html",
        s=data,
        bar=bar,
        debtors=debtors,
        lines=lines,
        month=shown,
        prev=summary.month_key(data.prev_month),
        next=summary.month_key(data.next_month) if data.next_month <= today else "",
        this_month=summary.month_key(today.replace(day=1)),
        money=domain.fmt_money,
        methods=METHODS,
        can_export=ctx.actor.is_admin,
    )


@web.get("/membership/summary.csv")
def summary_csv(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
    _admin: AdminActor,
    _confirmed: Confirmed,
    month: str = "",
) -> Response:
    data = _summary(db, ctx, perms, settings, page, month)
    svc = _svc(db, ctx, perms, settings.currency)
    body = summary.export_csv(svc, data, page.t)
    db.commit()
    name = f"payments-{summary.month_key(data.month)}.csv"
    return Response(
        body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@web.get("/membership/{membership_id}")
def detail_page(
    membership_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    perms.require(f"{MEMBERSHIP}.read")
    svc = _svc(db, ctx, perms, settings.currency)
    m = svc.get(membership_id, include_deleted=ctx.actor.is_admin)
    return _with_pay_state(request, _detail(page, svc, perms, m, pay_state=_pay_state(request)))


@web.post("/membership/{membership_id}")
async def detail_save(
    membership_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    svc = _svc(db, ctx, perms, settings.currency)
    m = svc.get(membership_id)
    values = _form(await request.form())
    if values.pop("discount_remove", "") == "true":
        values["discount_rule_id"] = ""
    try:
        result = svc.save(values, m, confirm=str(values.pop("confirm", "")))
    except ValidationFailed as exc:
        db.rollback()
        again = svc.get(membership_id)
        return _detail(page, svc, perms, again, exc.errors, 422, values, question=_question(exc))
    db.commit()
    if result.change:
        return redirect(f"/membership/{m.id}", flash=("info", "membership.flash.proposed"))
    return redirect(f"/membership/{m.id}", flash=("success", "membership.flash.saved"))


# ---- web: freeze periods ----------------------------------------------------------------


def _refused(
    page: Page, freeze_id: str, values: dict[str, Any], exc: ValidationFailed, at: str = "form"
) -> dict[str, Any]:
    """What the freeze card needs to say why a form or an action was refused, where the
    user acted: ``id`` (the period's, "" for a new one), ``values`` (what was typed),
    ``errors`` by field, ``at`` (``form``, or ``end``: the button under the period) and
    ``period``: the other period the texts name, when another period is the reason."""
    if not isinstance(exc, FreezeRefused):
        return {"id": freeze_id, "values": values, "errors": exc.errors, "at": at, "period": ""}
    day = "%d.%m.%Y"
    start, end = exc.period.start.strftime(day), exc.period.end
    period = (
        page.t.gettext("membership.freeze.period", start=start, end=end.strftime(day))
        if end is not None
        else page.t.gettext("membership.freeze.period_open", start=start)
    )
    return {"id": freeze_id, "values": values, "errors": exc.named, "at": at, "period": period}


def _freeze_done(membership_id: str, result: FreezeResult, done: str) -> Response:
    flash = ("info", "membership.flash.proposed") if result.change else ("success", done)
    return redirect(f"/membership/{membership_id}", flash=flash)


@web.post("/membership/{membership_id}/freezes")
async def freeze_add(
    membership_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    svc = _svc(db, ctx, perms, settings.currency)
    m = svc.get(membership_id)
    values = _form(await request.form())
    try:
        result = FreezeService(db, ctx, perms).save(m, values)
    except ValidationFailed as exc:
        db.rollback()
        refused = _refused(page, "", values, exc)
        return _detail(page, svc, perms, svc.get(membership_id), status=422, freeze_form=refused)
    db.commit()
    return _freeze_done(m.id, result, "membership.flash.freeze_saved")


@web.post("/membership/freezes/{freeze_id}")
async def freeze_save(
    freeze_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    fsvc = FreezeService(db, ctx, perms)
    f = fsvc.get(freeze_id)
    m = fsvc.membership(f)
    values = _form(await request.form())
    try:
        result = fsvc.save(m, values, f)
    except ValidationFailed as exc:
        db.rollback()
        svc = _svc(db, ctx, perms, settings.currency)
        refused = _refused(page, freeze_id, values, exc)
        return _detail(page, svc, perms, svc.get(m.id), status=422, freeze_form=refused)
    db.commit()
    return _freeze_done(m.id, result, "membership.flash.freeze_saved")


@web.post("/membership/freezes/{freeze_id}/end")
def freeze_end(
    freeze_id: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    fsvc = FreezeService(db, ctx, perms)
    f = fsvc.get(freeze_id)
    membership_id = f.membership_id
    try:
        result = fsvc.end(f)
    except ValidationFailed as exc:  # not started yet, or a later period depends on it
        db.rollback()
        svc = _svc(db, ctx, perms, settings.currency)
        refused = _refused(page, freeze_id, {}, exc, at="end")
        return _detail(page, svc, perms, svc.get(membership_id), status=422, freeze_form=refused)
    db.commit()
    return _freeze_done(membership_id, result, "membership.flash.freeze_ended")


@web.post("/membership/freezes/{freeze_id}/delete")
def freeze_delete(
    freeze_id: str,
    _admin: AdminActor,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    fsvc = FreezeService(db, ctx, perms)
    f = fsvc.get(freeze_id)
    try:
        fsvc.delete(f)
    except FreezeRefused as exc:  # a later period depends on it: say which, at the period
        db.rollback()
        svc = _svc(db, ctx, perms, settings.currency)
        refused = _refused(page, freeze_id, {}, exc)
        m = svc.get(f.membership_id, include_deleted=True)
        return _detail(page, svc, perms, m, status=422, freeze_form=refused)
    except ValidationFailed as exc:
        db.rollback()
        flash = ("error", next(iter(exc.errors.values())))
        return redirect(f"/membership/{f.membership_id}", flash=flash)
    db.commit()
    return redirect(
        f"/membership/{f.membership_id}", flash=("success", "membership.flash.freeze_deleted")
    )


@web.post("/membership/{membership_id}/payments")
async def payment_save(
    membership_id: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    svc = _svc(db, ctx, perms, settings.currency)
    m = svc.get(membership_id)
    form = _form(await request.form())
    # Only a local path: "//host" or "/\host" would send the browser to another site.
    raw = str(form.get("next") or "")
    back = raw if safe_next(raw) == raw else f"/membership/{m.id}"
    try:
        svc.record_payment(m, form, ctx.today(), confirm=str(form.get("confirm") or ""))
    except ValidationFailed as exc:
        db.rollback()
        # A question: the dialog opens again with it, and saving once more answers it.
        asked = exc.token if isinstance(exc, Question) else ""
        return _refused_payment(back, m.id, {**form, "confirm": asked}, exc.errors, settings)
    db.commit()
    return redirect(back, flash=("success", "membership.flash.payment"))


@web.post("/membership/{membership_id}/delete")
def delete_web(
    membership_id: str,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    svc = _svc(db, ctx, perms, settings.currency)
    try:
        svc.delete(svc.get(membership_id))
    except ValidationFailed as exc:  # it has payments: they are deleted first, on purpose
        db.rollback()
        flash = ("error", next(iter(exc.errors.values())))
        return redirect(f"/membership/{membership_id}", flash=flash)
    db.commit()
    return redirect("/membership", flash=("success", "membership.flash.deleted"))


@web.post("/membership/{membership_id}/restore")
def restore_web(
    membership_id: str,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    svc = _svc(db, ctx, perms, settings.currency)
    m = svc.get(membership_id, include_deleted=True)
    svc.restore(m)
    db.commit()
    return redirect(f"/membership/{m.id}", flash=("success", "membership.flash.restored"))


@web.post("/membership/payments/{payment_id}/delete")
def payment_delete_web(
    payment_id: str,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    p = _svc(db, ctx, perms, settings.currency).delete_payment(payment_id)
    db.commit()
    return redirect(
        f"/membership/{p.membership_id}", flash=("success", "membership.flash.payment_deleted")
    )


# ---- web: plans (admin tab) ---------------------------------------------------------------


def _plans_page(
    page: Page,
    db: Any,
    ctx: ClubContext,
    errors: dict[str, str] | None = None,
    v: dict[str, Any] | None = None,
    status: int = 200,
) -> Response:
    return page.render(
        "membership/plans.html",
        status_code=status,
        plans=PlanService(db, ctx).all(),
        money=domain.fmt_money,
        currencies=CURRENCIES,
        errors=errors or {},
        v=v or {},
        tab="membership_plans",
    )


@web.get("/admin/membership-plans")
def plans_page(page: PageDep, _admin: AdminActor, db: DbSession, ctx: ClubCtx) -> Response:
    return _plans_page(page, db, ctx)


@web.post("/admin/membership-plans")
async def plan_create(
    request: Request,
    page: PageDep,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
) -> Response:
    svc = PlanService(db, ctx)
    values = _form(await request.form())
    values.setdefault("is_active", "true")
    try:
        svc.create(svc.clean(values, settings.currency))
    except ValidationFailed as exc:
        db.rollback()
        return _plans_page(page, db, ctx, exc.errors, values, 422)
    db.commit()
    return redirect("/admin/membership-plans", flash=("success", "membership.flash.plan_saved"))


@web.post("/admin/membership-plans/{plan_id}")
async def plan_update(
    plan_id: str,
    request: Request,
    page: PageDep,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
) -> Response:
    svc = PlanService(db, ctx)
    plan = svc.repo.get(plan_id)
    values = _form(await request.form())
    values["is_active"] = values.get("is_active") == "true"
    values["counts_private"] = values.get("counts_private") == "true"
    try:
        svc.update(plan, svc.clean(values, settings.currency, plan.currency))
    except ValidationFailed as exc:
        db.rollback()
        key = next(iter(exc.errors.values()))
        return redirect("/admin/membership-plans", flash=("error", key))
    db.commit()
    return redirect("/admin/membership-plans", flash=("success", "membership.flash.plan_saved"))


@web.post("/admin/membership-plans/{plan_id}/delete")
def plan_delete(plan_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx) -> Response:
    svc = PlanService(db, ctx)
    svc.delete(svc.repo.get(plan_id))
    db.commit()
    return redirect("/admin/membership-plans", flash=("success", "membership.flash.plan_deleted"))


# ---- JSON API ---------------------------------------------------------------------------


def _plan_out(p: MembershipPlan) -> PlanOut:
    return PlanOut(
        id=p.id,
        name=p.name,
        price=p.price,
        currency=p.currency,
        duration_months=p.duration_months,
        sessions_count=p.sessions_count,
        counts_private=p.counts_private,
        is_active=p.is_active,
    )


def _payment_out(p: Payment) -> PaymentOut:
    return PaymentOut(
        id=p.id,
        membership_id=p.membership_id,
        athlete_id=p.athlete_id,
        paid_on=p.paid_on,
        amount=p.amount,
        method=PaymentMethod(p.method),
        note=p.note,
        deleted=p.deleted_at is not None,
    )


def _out(
    svc: MembershipService,
    perms: PermissionService,
    m: Membership,
    usage: Usage | None,
    *,
    details: bool = False,
    today: date | None = None,
    earlier: list[Debt] | None = None,
) -> MembershipOut:
    """``usage``: the membership's trainings (``svc.usage``), None for one by time only.
    ``today``: the club's day, asked here when the caller has not got it. ``earlier``:
    what the athlete owes for the other memberships (the list gives it)."""
    a = svc.athlete(m.athlete_id)
    money = perms.can_read(PAYMENT)
    counted = usage is not None and usage.counted
    today = today or svc.ctx.today()
    fz = freezes.overview(m, today)
    return MembershipOut(
        id=m.id,
        athlete_id=m.athlete_id,
        athlete_name=a.full_name,
        plan_id=m.plan_id,
        plan_name=m.plan.name,
        start_date=m.start_date,
        end_date=m.end_date,
        price=m.price,
        base_price=m.base_price,
        discount_amount=m.discount_amount,
        discount_name=m.discount_name,
        discount_percent=m.discount_percent,
        discount_people=m.discount_people,
        currency=m.currency,
        effective_end_date=fz.end,
        frozen_days=fz.days,
        frozen=fz.current is not None,
        frozen_until=fz.current.freeze.end_date if fz.current is not None else None,
        note=m.note,
        status=trainings.state(m, today, usage),
        sessions_total=m.sessions_total,
        sessions_before=m.sessions_before if m.sessions_total is not None else None,
        sessions_used=usage.used if usage is not None and counted else None,
        sessions_left=usage.left if usage is not None and counted else None,
        sessions_over=usage.over if usage is not None and counted else None,
        paid=domain.paid(m) if money else None,
        debt=domain.debt(m) if money else None,
        debt_earlier=[
            {"membership_id": x.id, "plan_name": x.plan.name, "debt": owed, "currency": x.currency}
            for x, owed in earlier
        ]
        if money and earlier is not None
        else None,
        athlete_left=a.status == AthleteStatus.LEFT.value,
        deleted=m.deleted_at is not None,
        payments=[_payment_out(p) for p in m.payments if p.deleted_at is None]
        if details and money
        else None,
        freezes=[_freeze_out(x) for x in fz.periods] if details else None,
    )


def _freeze_out(x: Period) -> FreezeOut:
    f = x.freeze
    return FreezeOut(
        id=f.id,
        membership_id=f.membership_id,
        start_date=f.start_date,
        end_date=f.end_date,
        reason=f.reason,
        days=x.days,
        state=x.state,
        deleted=f.deleted_at is not None,
    )


def _api_result(svc: MembershipService, perms: PermissionService, result: SaveResult) -> Response:
    if result.change is not None:
        return JSONResponse(ProposalOut(change_id=result.change.id).model_dump(), 202)
    assert result.membership is not None
    m = result.membership
    body = _out(svc, perms, m, svc.usage([m]).get(m.id), details=True).model_dump(mode="json")
    return JSONResponse(body, 201 if result.created else 200)


@api.get("/plans", response_model=list[PlanOut])
def api_plans(db: DbSession, ctx: ClubCtx, perms: Perms) -> list[PlanOut]:
    perms.require(f"{MEMBERSHIP}.read")
    return [_plan_out(p) for p in PlanService(db, ctx).all()]


@api.post("/plans", status_code=201, response_model=PlanOut)
def api_plan_create(
    body: PlanIn, _admin: AdminActor, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> PlanOut:
    svc = PlanService(db, ctx)
    plan = svc.create(svc.clean(body.model_dump(mode="json"), settings.currency))
    db.commit()
    return _plan_out(plan)


@api.patch("/plans/{plan_id}", response_model=PlanOut)
def api_plan_update(
    plan_id: str,
    body: PlanIn,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
) -> PlanOut:
    svc = PlanService(db, ctx)
    plan = svc.repo.get(plan_id)
    plan = svc.update(
        plan, svc.clean(body.model_dump(mode="json"), settings.currency, plan.currency)
    )
    db.commit()
    return _plan_out(plan)


@api.delete("/plans/{plan_id}", status_code=204)
def api_plan_delete(plan_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx) -> Response:
    svc = PlanService(db, ctx)
    svc.delete(svc.repo.get(plan_id))
    db.commit()
    return Response(status_code=204)


@api.get("/summary", response_model=SummaryOut)
def api_summary(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
    month: str = "",
) -> SummaryOut:
    """Payments of one month (``month=YYYY-MM``, default: this month) and today's debt."""
    data = _summary(db, ctx, perms, settings, page, month)
    return SummaryOut(
        month=summary.month_key(data.month),
        currency=data.currency,
        received=data.received,
        previous=data.previous,
        payments=data.counted,
        foreign=data.foreign,
        payers=data.payers,
        by_method=data.by_method,
        by_club=[{"label": label, "amount": amount} for label, amount in data.by_club],
        by_plan=[{"label": label, "amount": amount} for label, amount in data.by_plan],
        debt=data.debt,
        debtors=[
            {
                "athlete_id": d.athlete.id,
                "athlete_name": d.athlete.full_name,
                "membership_id": d.membership.id,
                "debt": d.debt,
                "currency": d.currency,
                "left": d.left,
                "memberships": [
                    {"membership_id": x.membership.id, "debt": x.debt, "earlier": x.earlier}
                    for x in d.debts
                ],
            }
            for d in data.debtors
        ],
    )


@api.get("", response_model=list[MembershipOut])
def api_list(
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
    tab: str = "all",
    club: str = "",
    plan: str = "",
) -> list[MembershipOut]:
    perms.require(f"{MEMBERSHIP}.read")
    svc = _svc(db, ctx, perms, settings.currency)
    hidden = hidden_ui(db, ctx.actor)
    _require_tab(perms, tab)
    tabs = visible_tabs(hidden, svc.has_sessions(), payments=perms.can_read(PAYMENT))
    tab = tab if tab in TABS else "all"
    tab = tab if tab in tabs else "active"
    club, plan = _visible_filters(hidden, club, plan)
    today = ctx.today()
    rows = svc.rows(today, tab=tab, member_club_id=club, plan_id=plan)
    return [_out(svc, perms, r.membership, r.usage, today=today, earlier=r.earlier) for r in rows]


@api.get("/athletes/{athlete_id}", response_model=list[MembershipOut])
def api_athlete(
    athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> list[MembershipOut]:
    perms.require(f"{MEMBERSHIP}.read")
    svc = _svc(db, ctx, perms, settings.currency)
    svc.athlete(athlete_id)
    history = svc.history(athlete_id)
    usage = svc.usage(history)
    return [_out(svc, perms, m, usage.get(m.id), details=True) for m in history]


@api.get("/{membership_id}", response_model=MembershipOut)
def api_get(
    membership_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> MembershipOut:
    perms.require(f"{MEMBERSHIP}.read")
    svc = _svc(db, ctx, perms, settings.currency)
    m = svc.get(membership_id, include_deleted=ctx.actor.is_admin)
    return _out(svc, perms, m, svc.usage([m]).get(m.id), details=True)


@api.post(
    "", status_code=201, response_model=MembershipOut, responses={202: {"model": ProposalOut}}
)
def api_create(
    body: MembershipIn, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, perms, settings.currency)
    raw = body.model_dump(mode="json", exclude_unset=True)
    result = svc.save(raw, None, confirm=bool(raw.pop("confirm", False)))
    db.commit()
    return _api_result(svc, perms, result)


@api.patch(
    "/{membership_id}", response_model=MembershipOut, responses={202: {"model": ProposalOut}}
)
def api_update(
    membership_id: str,
    body: MembershipIn,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    svc = _svc(db, ctx, perms, settings.currency)
    m = svc.get(membership_id)
    raw = body.model_dump(mode="json", exclude_unset=True)
    raw.pop("athlete_id", None)
    result = svc.save(raw, m, confirm=bool(raw.pop("confirm", False)))
    db.commit()
    return _api_result(svc, perms, result)


@api.delete("/{membership_id}", status_code=204)
def api_delete(
    membership_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> Response:
    perms.require(f"{MEMBERSHIP}.delete")
    svc = _svc(db, ctx, perms, settings.currency)
    svc.delete(svc.get(membership_id))
    db.commit()
    return Response(status_code=204)


@api.post("/{membership_id}/restore", response_model=MembershipOut)
def api_restore(
    membership_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> MembershipOut:
    perms.require(f"{MEMBERSHIP}.restore")
    svc = _svc(db, ctx, perms, settings.currency)
    m = svc.get(membership_id, include_deleted=True)
    svc.restore(m)
    db.commit()
    return _out(svc, perms, m, svc.usage([m]).get(m.id), details=True)


@api.get("/{membership_id}/payments", response_model=list[PaymentOut])
def api_payments(
    membership_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> list[PaymentOut]:
    perms.require(f"{PAYMENT}.read")
    m = _svc(db, ctx, perms, settings.currency).get(membership_id)
    return [_payment_out(p) for p in m.payments if p.deleted_at is None]


@api.post("/{membership_id}/payments", status_code=201, response_model=PaymentOut)
def api_payment_create(
    membership_id: str,
    body: PaymentIn,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> PaymentOut:
    svc = _svc(db, ctx, perms, settings.currency)
    m = svc.get(membership_id)
    raw = body.model_dump(mode="json")
    p = svc.record_payment(m, raw, ctx.today(), confirm=bool(raw.pop("confirm", False)))
    db.commit()
    return _payment_out(p)


@api.delete("/payments/{payment_id}", status_code=204)
def api_payment_delete(
    payment_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> Response:
    perms.require(f"{PAYMENT}.delete")
    _svc(db, ctx, perms, settings.currency).delete_payment(payment_id)
    db.commit()
    return Response(status_code=204)


# ---- JSON API: freeze periods -------------------------------------------------------------


def _api_refused(exc: FreezeRefused) -> Response:
    """422 as for every refused input, plus ``period``: the other period of the
    membership that is in the way or would be left outside the term."""
    period = {
        "start_date": exc.period.start.isoformat(),
        "end_date": exc.period.end.isoformat() if exc.period.end else None,
    }
    return JSONResponse({"detail": "validation_error", "errors": exc.errors, "period": period}, 422)


def _freeze_result(result: FreezeResult, today: date) -> Response:
    if result.change is not None:
        return JSONResponse(ProposalOut(change_id=result.change.id).model_dump(), 202)
    assert result.freeze is not None
    body = _freeze_out(freezes.period(result.freeze, today)).model_dump(mode="json")
    return JSONResponse(body, 201 if result.created else 200)


@api.get("/{membership_id}/freezes", response_model=list[FreezeOut])
def api_freezes(
    membership_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> list[FreezeOut]:
    """The freeze periods of a membership, the earliest first."""
    perms.require(f"{MEMBERSHIP}.read")
    m = _svc(db, ctx, perms, settings.currency).get(membership_id)
    return [_freeze_out(x) for x in freezes.overview(m, ctx.today()).periods]


@api.post(
    "/{membership_id}/freezes",
    status_code=201,
    response_model=FreezeOut,
    responses={202: {"model": ProposalOut}},
)
def api_freeze_create(
    membership_id: str,
    body: FreezeIn,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    """Freeze a membership from ``start_date`` (inside its term) through ``end_date``,
    or until it is ended when ``end_date`` is left out. 422 with ``errors``: the period
    overlaps another one, starts outside the term, or freezing is switched off in the
    club (``errors._``); when another period is the reason, ``period`` names it. 202:
    the caller may only propose, a change request was made."""
    m = _svc(db, ctx, perms, settings.currency).get(membership_id)
    try:
        result = FreezeService(db, ctx, perms).save(m, body.model_dump(mode="json"))
    except FreezeRefused as exc:
        db.rollback()
        return _api_refused(exc)
    db.commit()
    return _freeze_result(result, ctx.today())


@api.patch(
    "/freezes/{freeze_id}", response_model=FreezeOut, responses={202: {"model": ProposalOut}}
)
def api_freeze_update(
    freeze_id: str, body: FreezeIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """Correct a period; a field that is not sent stays, ``end_date: null`` opens it.
    422 with ``period``: it would overlap that period, or leave it outside the term."""
    fsvc = FreezeService(db, ctx, perms)
    f = fsvc.get(freeze_id)
    try:
        result = fsvc.save(fsvc.membership(f), body.model_dump(mode="json", exclude_unset=True), f)
    except FreezeRefused as exc:
        db.rollback()
        return _api_refused(exc)
    db.commit()
    return _freeze_result(result, ctx.today())


@api.post(
    "/freezes/{freeze_id}/end", response_model=FreezeOut, responses={202: {"model": ProposalOut}}
)
def api_freeze_end(freeze_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    """End a freeze that runs: yesterday becomes its last frozen day. One that started
    today has frozen no day and is removed instead (``deleted: true`` in the answer).
    Works with freezing switched off in the club too. 422: the period has not started
    yet (correct or delete it), or a later period fits the term only because of this
    one (``period`` names it; ``errors._`` is ``...freeze_leaves_outside_off`` while
    freezing is switched off, when that period cannot be corrected first)."""
    fsvc = FreezeService(db, ctx, perms)
    try:
        result = fsvc.end(fsvc.get(freeze_id))
    except FreezeRefused as exc:
        db.rollback()
        return _api_refused(exc)
    db.commit()
    return _freeze_result(result, ctx.today())


@api.delete("/freezes/{freeze_id}", status_code=204)
def api_freeze_delete(freeze_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    """Remove a period (administrators; it can be restored from the trash). 422 with
    ``period``: that later period fits the term only because of this one."""
    perms.require(f"{MEMBERSHIP}.delete")
    fsvc = FreezeService(db, ctx, perms)
    try:
        fsvc.delete(fsvc.get(freeze_id))
    except FreezeRefused as exc:
        db.rollback()
        return _api_refused(exc)
    db.commit()
    return Response(status_code=204)


# The discounts first: /membership/{id} would take their addresses.
web_router = APIRouter()
web_router.include_router(discount_routes.web)
web_router.include_router(payment_routes.web)
web_router.include_router(web)
api_router = APIRouter()
api_router.include_router(discount_routes.api)
api_router.include_router(payment_routes.api)
api_router.include_router(api)
