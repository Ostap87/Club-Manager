"""Equipment pages ("/equipment": the things, their issues and returns) and the API."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from typing import Any

from fastapi import Request
from fastapi.responses import Response

from app.core.auth.deps import ClubCtx, DbSession
from app.core.errors import ValidationFailed
from app.core.filters import QUICK, Field, FilterBar, Option, Params, multi_params
from app.core.i18n import Translator
from app.core.money import CURRENCIES, fmt_money
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.athletes.filters import club_field, people_bar
from app.modules.athletes.service import MemberClubService
from app.modules.equipment.models import EquipmentIssue, EquipmentItem
from app.modules.equipment.schemas import (
    IssueIn,
    IssueOut,
    IssuePatch,
    ItemIn,
    ItemOut,
    ReturnIn,
)
from app.modules.equipment.service import (
    CONDITIONS,
    ISSUE,
    ISSUE_STATUSES,
    ITEM,
    ITEM_STATUSES,
    KINDS,
    EquipmentService,
    IssueRow,
    ItemRow,
)

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["equipment"])

ITEM_FIELDS = ("name", "kind", "size", "inventory_number", "condition")
ISSUE_FIELDS = ("item_id", "athlete_id", "issued_on", "due_on", "deposit", "currency", "note")
EDIT_FIELDS = ISSUE_FIELDS[2:]
RETURN_FIELDS = ("returned_on", "condition")
ISSUE_TABS = (*ISSUE_STATUSES, "all")
TONES = {
    "free": "success",
    "issued": "accent",
    "open": "accent",
    "overdue": "danger",
    "returned": "muted",
    "lost": "muted",
}
# Where the form was opened, so that "cancel" leads back there.
PROFILE, ITEM_PAGE, ITEM_LIST = "athlete", "item", "items"


def _common(svc: EquipmentService) -> dict[str, Any]:
    return {
        "money": fmt_money,
        "tones": TONES,
        "kinds": KINDS,
        "conditions": CONDITIONS,
        "currencies": CURRENCIES,
        "can_manage": svc.can_manage(),
        "can_see_issues": svc.can_see_issues(),
        "can_issue": svc.can_issue(),
        "can_update_issues": svc.can_update_issues(),
        "can_open_athlete": svc.perms.can("athlete.core.read"),
    }


async def _form(request: Request, fields: Sequence[str]) -> dict[str, Any]:
    form = await request.form()
    return {k: str(form.get(k) or "") for k in fields}


def _amount(value: Any) -> str:
    return "" if value is None else f"{value:.2f}".replace(".", ",")


def _back(issue: EquipmentIssue, back: str) -> str:
    if back == PROFILE:
        return f"/athletes/{issue.athlete_id}#equipment"
    return f"/equipment/items/{issue.item_id}"


def _cancel(back: str, item_id: str, athlete_id: str) -> str:
    """The ids of a new issue come from the address or the form: only real-looking ones."""
    if back == PROFILE and athlete_id.isalnum():
        return f"/athletes/{athlete_id}#equipment"
    if back == ITEM_PAGE and item_id.isalnum():
        return f"/equipment/items/{item_id}"
    return "/equipment" if back == ITEM_LIST else "/equipment/issues"


# ---- the things -----------------------------------------------------------------------


def _kind_field(used: Iterable[str], t: Translator, params: Params) -> list[Field]:
    """The kinds there are; one the address names stays, so its chip says why the list is
    empty."""
    asked = {k for k in params.get("kind", ()) if k in KINDS}
    offered = {*used, *asked}
    if len(offered) < 2 and not asked:
        return []
    options = tuple(Option(k, t.gettext(f"equipment.kind.{k}")) for k in KINDS if k in offered)
    return [Field("kind", t.gettext("equipment.field.kind"), "choice", options, QUICK)]


@web.get("/equipment")
def items_page(request: Request, page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    svc = EquipmentService(db, ctx)
    params = multi_params(request.query_params.multi_items())
    t = page.t
    statuses = tuple(Option(s, t.gettext(f"equipment.status.{s}")) for s in ITEM_STATUSES)
    fields = [
        Field("status", t.gettext("equipment.filter.status"), "choice", statuses, QUICK),
        *_kind_field(svc.kinds(), t, params),
    ]
    search = "equipment.search.holder" if svc.can_see_issues() else "equipment.search"
    bar = FilterBar("equipment", "/equipment", fields, params, t, t.gettext(search))
    pager = bar.paginate(svc.items(q=bar.q, kind=bar.one("kind"), status=bar.one("status")))
    return page.render(
        "equipment/items.html",
        rows=pager.rows,
        pager=pager,
        bar=bar,
        any_items=bool(pager.rows) or svc.has_items(),
        **_common(svc),
    )


def _item_form(
    page: Any, svc: EquipmentService, item: EquipmentItem | None, values: Any, errors: Any
) -> Response:
    return page.render(  # type: ignore[no-any-return]
        "equipment/item_form.html",
        status_code=422 if errors else 200,
        item=item,
        v=values,
        errors=errors,
        **_common(svc),
    )


@web.get("/equipment/items/new")
def item_new(page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    svc = EquipmentService(db, ctx)
    svc.perms.require(f"{ITEM}.create")
    return _item_form(page, svc, None, {"kind": KINDS[0], "condition": "good"}, {})


@web.post("/equipment/items/new")
async def item_create(request: Request, page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    svc = EquipmentService(db, ctx)
    raw = await _form(request, ITEM_FIELDS)
    try:
        item = svc.save_item(raw)
    except ValidationFailed as exc:
        db.rollback()
        return _item_form(page, svc, None, raw, exc.errors)
    db.commit()
    return redirect(f"/equipment/items/{item.id}", flash=("success", "equipment.flash.item_added"))


@web.get("/equipment/items/{item_id}")
def item_page(item_id: str, page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    svc = EquipmentService(db, ctx)
    item = svc.item(item_id)
    history = svc.issues(item_id=item.id) if svc.can_see_issues() else []
    return page.render(
        "equipment/item.html",
        row=svc.item_row(item),
        current=next((r for r in history if r.issue.is_open), None),
        history=[r for r in history if not r.issue.is_open],
        **_common(svc),
    )


@web.get("/equipment/items/{item_id}/edit")
def item_edit(item_id: str, page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    svc = EquipmentService(db, ctx)
    svc.perms.require(f"{ITEM}.update")
    item = svc.item(item_id)
    return _item_form(page, svc, item, {k: getattr(item, k) for k in ITEM_FIELDS}, {})


@web.post("/equipment/items/{item_id}/edit")
async def item_update(
    item_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx
) -> Response:
    svc = EquipmentService(db, ctx)
    svc.perms.require(f"{ITEM}.update")
    item = svc.item(item_id)
    raw = await _form(request, ITEM_FIELDS)
    try:
        svc.save_item(raw, item)
    except ValidationFailed as exc:
        db.rollback()
        return _item_form(page, svc, item, raw, exc.errors)
    db.commit()
    return redirect(f"/equipment/items/{item.id}", flash=("success", "common.saved"))


@web.post("/equipment/items/{item_id}/delete")
def item_delete(item_id: str, db: DbSession, ctx: ClubCtx) -> Response:
    svc = EquipmentService(db, ctx)
    item = svc.item(item_id)
    try:
        svc.delete_item(item)
    except ValidationFailed as exc:
        db.rollback()
        return redirect(f"/equipment/items/{item_id}", flash=("error", exc.errors["_"]))
    db.commit()
    return redirect("/equipment", flash=("success", "common.deleted"))


# ---- issues ---------------------------------------------------------------------------


@web.get("/equipment/issues")
def issues_page(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, status: str = "open"
) -> Response:
    svc = EquipmentService(db, ctx)
    status = status if status in ISSUE_TABS else "open"
    params = multi_params(request.query_params.multi_items())
    clubs: list[Field] = []
    if svc.perms.can_read("athlete.core"):
        clubs = [
            replace(f, place="person")
            for f in club_field(MemberClubService(db, ctx).visible(), page.t, params)
        ]
    # The state of an issue is the tab.
    people = people_bar(
        db,
        ctx,
        svc.perms,
        page.t,
        request,
        "issues",
        "/equipment/issues",
        [
            *_kind_field(svc.issue_kinds(), page.t, params),
            Field("due", page.t.gettext("equipment.field.due_on"), "dates", place=QUICK),
            *clubs,
        ],
        keep=[("status", status)],
    )
    bar = people.bar
    bar.placeholder = page.t.gettext("equipment.issues.search")
    chosen = people.people.read(params)
    found = svc.find_issues(
        status="" if status == "all" else status,
        q=bar.q,
        kind=bar.one("kind"),
        due=bar.days("due"),
        club=bar.one("club"),
        narrow=people.people.ids(chosen),
    )
    pager = bar.paginate(found)
    return page.render(
        "equipment/issues.html",
        rows=svc.issues_by_ids(pager.rows),
        pager=pager,
        bar=bar,
        status=status,
        tabs=ISSUE_TABS,
        **_common(svc),
    )


def _issue_form(
    page: Any, svc: EquipmentService, values: dict[str, Any], errors: Any, back: str
) -> Response:
    return page.render(  # type: ignore[no-any-return]
        "equipment/issue_form.html",
        status_code=422 if errors else 200,
        row=None,
        items=svc.free_items(),
        athletes=svc.athletes(),
        cancel=_cancel(back, values["item_id"], values["athlete_id"]),
        v=values,
        errors=errors,
        back=back,
        **_common(svc),
    )


@web.get("/equipment/issues/new")
def issue_new(
    page: PageDep, db: DbSession, ctx: ClubCtx, item: str = "", athlete: str = "", back: str = ""
) -> Response:
    svc = EquipmentService(db, ctx)
    svc.perms.require(f"{ISSUE}.create")
    start = {
        "item_id": item,
        "athlete_id": athlete,
        "issued_on": ctx.today().isoformat(),
        "currency": "UAH",
    }
    return _issue_form(page, svc, start, {}, back)


@web.post("/equipment/issues/new")
async def issue_create(request: Request, page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    svc = EquipmentService(db, ctx)
    raw = await _form(request, (*ISSUE_FIELDS, "back"))
    back = raw.pop("back")
    try:
        issue = svc.give(raw)
    except ValidationFailed as exc:
        db.rollback()
        return _issue_form(page, svc, raw, exc.errors, back)
    db.commit()
    return redirect(_back(issue, back), flash=("success", "equipment.flash.issued"))


def _edit_form(
    page: Any, svc: EquipmentService, issue: EquipmentIssue, values: Any, errors: Any, back: str
) -> Response:
    return page.render(  # type: ignore[no-any-return]
        "equipment/issue_form.html",
        status_code=422 if errors else 200,
        row=svc.issue_rows([issue])[0],
        cancel=_cancel(back, issue.item_id, issue.athlete_id),
        v=values,
        errors=errors,
        back=back,
        **_common(svc),
    )


@web.get("/equipment/issues/{issue_id}/edit")
def issue_edit(
    issue_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, back: str = ""
) -> Response:
    svc = EquipmentService(db, ctx)
    svc.perms.require(f"{ISSUE}.update")
    issue = svc.issue(issue_id)
    if not issue.is_open:
        return redirect(_back(issue, back), flash=("error", "equipment.error.already_returned"))
    values = {k: getattr(issue, k) for k in EDIT_FIELDS}
    values["deposit"] = _amount(issue.deposit)
    return _edit_form(page, svc, issue, values, {}, back)


@web.post("/equipment/issues/{issue_id}/edit")
async def issue_update(
    issue_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx
) -> Response:
    svc = EquipmentService(db, ctx)
    issue = svc.issue(issue_id)
    raw = await _form(request, (*EDIT_FIELDS, "back"))
    back = raw.pop("back")
    try:
        svc.update_issue(issue, raw)
    except ValidationFailed as exc:
        db.rollback()
        return _edit_form(page, svc, issue, raw, exc.errors, back)
    db.commit()
    return redirect(_back(issue, back), flash=("success", "common.saved"))


def _return_form(
    page: Any, svc: EquipmentService, issue: EquipmentIssue, values: Any, errors: Any, back: str
) -> Response:
    return page.render(  # type: ignore[no-any-return]
        "equipment/return_form.html",
        status_code=422 if errors else 200,
        row=svc.issue_rows([issue])[0],
        cancel=_cancel(back, issue.item_id, issue.athlete_id),
        v=values,
        errors=errors,
        back=back,
        **_common(svc),
    )


@web.get("/equipment/issues/{issue_id}/return")
def return_new(
    issue_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, back: str = ""
) -> Response:
    svc = EquipmentService(db, ctx)
    svc.perms.require(f"{ISSUE}.update")
    issue = svc.issue(issue_id)
    if not issue.is_open:
        return redirect(_back(issue, back), flash=("error", "equipment.error.already_returned"))
    item = svc.item(issue.item_id)
    start = {"returned_on": ctx.today().isoformat(), "condition": item.condition}
    return _return_form(page, svc, issue, start, {}, back)


@web.post("/equipment/issues/{issue_id}/return")
async def return_create(
    issue_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx
) -> Response:
    svc = EquipmentService(db, ctx)
    issue = svc.issue(issue_id)
    raw = await _form(request, (*RETURN_FIELDS, "back"))
    back = raw.pop("back")
    try:
        svc.take_back(issue, raw)
    except ValidationFailed as exc:
        db.rollback()
        return _return_form(page, svc, issue, raw, exc.errors, back)
    db.commit()
    return redirect(_back(issue, back), flash=("success", "equipment.flash.returned"))


@web.post("/equipment/issues/{issue_id}/delete")
def issue_delete(issue_id: str, db: DbSession, ctx: ClubCtx) -> Response:
    svc = EquipmentService(db, ctx)
    issue = svc.issue(issue_id)
    svc.delete_issue(issue)
    db.commit()
    return redirect(f"/equipment/items/{issue.item_id}", flash=("success", "common.deleted"))


# ---- API ------------------------------------------------------------------------------


def _item_out(row: ItemRow) -> ItemOut:
    i = row.item
    return ItemOut(
        id=i.id,
        name=i.name,
        kind=i.kind,
        size=i.size,
        inventory_number=i.inventory_number,
        condition=i.condition,
        status=row.status,
        due_on=row.issue.due_on if row.issue is not None else None,
    )


def _issue_out(row: IssueRow) -> IssueOut:
    i = row.issue
    return IssueOut(
        id=i.id,
        item_id=i.item_id,
        item_name=row.item.name,
        inventory_number=row.item.inventory_number,
        athlete_id=i.athlete_id,
        athlete_name=row.athlete.full_name,
        issued_on=i.issued_on,
        due_on=i.due_on,
        deposit=i.deposit,
        currency=i.currency,
        note=i.note,
        returned_on=i.returned_on,
        returned_condition=i.returned_condition,
        status=row.status,
    )


@api.get("/equipment/items", response_model=list[ItemOut])
def api_items(
    db: DbSession, ctx: ClubCtx, q: str = "", kind: str = "", status: str = ""
) -> list[ItemOut]:
    """The club's things. ``status``: free, issued (the overdue too),
    overdue or lost."""
    rows = EquipmentService(db, ctx).items(q=q, kind=kind, status=status)
    return [_item_out(r) for r in rows]


@api.post("/equipment/items", response_model=ItemOut, status_code=201)
def api_item_create(body: ItemIn, db: DbSession, ctx: ClubCtx) -> ItemOut:
    svc = EquipmentService(db, ctx)
    item = svc.save_item(body.model_dump(exclude_unset=True))
    db.commit()
    return _item_out(svc.item_row(item))


@api.get("/equipment/items/{item_id}", response_model=ItemOut)
def api_item(item_id: str, db: DbSession, ctx: ClubCtx) -> ItemOut:
    svc = EquipmentService(db, ctx)
    return _item_out(svc.item_row(svc.item(item_id)))


@api.patch("/equipment/items/{item_id}", response_model=ItemOut)
def api_item_update(item_id: str, body: ItemIn, db: DbSession, ctx: ClubCtx) -> ItemOut:
    """Change the fields that are sent; an empty text clears the size or the number."""
    svc = EquipmentService(db, ctx)
    item = svc.save_item(body.model_dump(exclude_unset=True), svc.item(item_id))
    db.commit()
    return _item_out(svc.item_row(item))


@api.delete("/equipment/items/{item_id}", status_code=204)
def api_item_delete(item_id: str, db: DbSession, ctx: ClubCtx) -> None:
    """Into the deleted records (administrators only); refused while it is issued."""
    svc = EquipmentService(db, ctx)
    svc.delete_item(svc.item(item_id))
    db.commit()


@api.get("/equipment/issues", response_model=list[IssueOut])
def api_issues(
    db: DbSession, ctx: ClubCtx, status: str = "", athlete_id: str = "", item_id: str = ""
) -> list[IssueOut]:
    """Issues of the athletes the user may see, 300 at most. ``status``: open (the overdue
    too), overdue or returned."""
    rows = EquipmentService(db, ctx).issues(status=status, athlete_id=athlete_id, item_id=item_id)
    return [_issue_out(r) for r in rows]


@api.post("/equipment/issues", response_model=IssueOut, status_code=201)
def api_issue_create(body: IssueIn, db: DbSession, ctx: ClubCtx) -> IssueOut:
    """Give a thing to an athlete. 422 while the thing is with somebody."""
    svc = EquipmentService(db, ctx)
    issue = svc.give(body.model_dump(exclude_unset=True))
    db.commit()
    return _issue_out(svc.issue_rows([issue])[0])


@api.get("/equipment/issues/{issue_id}", response_model=IssueOut)
def api_issue(issue_id: str, db: DbSession, ctx: ClubCtx) -> IssueOut:
    svc = EquipmentService(db, ctx)
    return _issue_out(svc.issue_rows([svc.issue(issue_id)])[0])


@api.patch("/equipment/issues/{issue_id}", response_model=IssueOut)
def api_issue_update(issue_id: str, body: IssuePatch, db: DbSession, ctx: ClubCtx) -> IssueOut:
    """Correct or extend an open issue; the fields that are not sent stay."""
    svc = EquipmentService(db, ctx)
    issue = svc.update_issue(svc.issue(issue_id), body.model_dump(exclude_unset=True))
    db.commit()
    return _issue_out(svc.issue_rows([issue])[0])


@api.post("/equipment/issues/{issue_id}/return", response_model=IssueOut)
def api_issue_return(issue_id: str, body: ReturnIn, db: DbSession, ctx: ClubCtx) -> IssueOut:
    """The thing is back; its condition becomes the condition of the thing."""
    svc = EquipmentService(db, ctx)
    issue = svc.take_back(svc.issue(issue_id), body.model_dump(exclude_unset=True))
    db.commit()
    return _issue_out(svc.issue_rows([issue])[0])


@api.delete("/equipment/issues/{issue_id}", status_code=204)
def api_issue_delete(issue_id: str, db: DbSession, ctx: ClubCtx) -> None:
    """An issue recorded by mistake, into the deleted records (administrators only)."""
    svc = EquipmentService(db, ctx)
    svc.delete_issue(svc.issue(issue_id))
    db.commit()
