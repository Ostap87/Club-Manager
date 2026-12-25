"""Expenses pages ("/expenses": the month, the form, the categories, the receipt, the
CSV) and the API."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

from fastapi import File, Form, Request, UploadFile
from fastapi.responses import Response
from starlette.datastructures import FormData
from starlette.datastructures import UploadFile as StarletteUpload

from app.core.audit.service import record_download
from app.core.auth.confirm import Confirmed
from app.core.auth.deps import ClubCtx, DbSession, Perms, SettingsDep
from app.core.config import Settings
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.filters import QUICK, Field, FilterBar, Option, ends_of, multi_params
from app.core.money import fmt_money
from app.core.storage import StorageDep, file_response
from app.core.storage.held import held, hold, release
from app.core.storage.names import document_name
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect
from app.modules.expenses.models import Expense, ExpenseCategory
from app.modules.expenses.schemas import (
    CategoryIn,
    CategoryOut,
    CategoryTotalOut,
    ExpenseIn,
    ExpenseOut,
    MonthOut,
)
from app.modules.expenses.service import (
    FIELDS,
    FIRST_DAY,
    NAME_MAX,
    NOTE_MAX,
    RECEIPT,
    BadMonth,
    ExpenseFilter,
    ExpenseService,
    Month,
    add_months,
    month_key,
    parse_month,
)

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["expenses"])

BAD_MONTH = "expenses.error.month"
CATEGORIES = "/expenses/categories"


def receipt_url(e: Expense, base: str = "/expenses") -> str | None:
    if not e.receipt_key:
        return None
    # The key changes with every upload: so does the address, and browsers load it anew.
    version = e.receipt_key.rsplit("/", 1)[-1].split(".")[0][-8:]
    return f"{base}/{e.id}/receipt?v={version}"


def _bar(page: Page, svc: ExpenseService, first: date) -> FilterBar:
    """The filters of the month; what the address asks for and the club does not have (a
    category of a link) is left out."""
    _ = page.t.gettext
    categories = tuple(Option(c.id, c.name) for c in svc.categories())
    return FilterBar(
        "expenses",
        "/expenses",
        [
            Field("category", _("expenses.field.category_id"), "multi", categories, QUICK),
            Field("receipt", _("expenses.receipt"), "bool", place=QUICK),
            Field(
                "amount",
                _("expenses.field.amount"),
                "range",
                place=QUICK,
                unit=svc.currency,
                step="0.01",
            ),
        ],
        multi_params(page.request.query_params.multi_items()),
        page.t,
        _("expenses.search"),
        keep=[("month", month_key(first))],
    )


def _chosen(bar: FilterBar) -> ExpenseFilter:
    ends = ends_of(bar.values.get("amount"))
    low, high = (None if v is None else Decimal(str(v)) for v in ends)
    return ExpenseFilter(tuple(bar.many("category")), bar.q, bar.one("receipt"), (low, high))


def _csv(body: bytes, name: str) -> Response:
    return Response(
        body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


# ---- the month ------------------------------------------------------------------------


@web.get("/expenses")
def month_page(
    page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms, month: str = ""
) -> Response:
    svc = ExpenseService(db, ctx, perms)
    svc.require("read")
    svc.ensure_categories()
    db.commit()
    today = page.today()
    this = today.replace(day=1)
    try:
        first = parse_month(month, today)
    except BadMonth:
        first = this
    bar = _bar(page, svc, first)
    m = svc.month(first, _chosen(bar))
    following = add_months(first, 1)
    return page.render(
        "expenses/list.html",
        m=m,
        bar=bar,
        of_category={
            c.category.id: bar.address(lambda n, _v: n == "category")
            + f"&{urlencode({'category': c.category.id})}"
            for c in m.by_category
        },
        month=month_key(first),
        prev=month_key(add_months(first, -1)) if first > FIRST_DAY else "",
        next=month_key(following) if following <= this else "",
        this_month=month_key(this),
        money=fmt_money,
        receipt_url=receipt_url,
        can_create=svc.can("create"),
        can_update=svc.can("update"),
        can_delete=svc.can("delete"),
        can_export=svc.can("export"),
    )


@web.get("/expenses/export.csv")
def month_csv(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    _confirmed: Confirmed,
    month: str = "",
) -> Response:
    """The month as the page shows it, with the same filters in the address."""
    svc = ExpenseService(db, ctx, perms)
    svc.require("read")
    try:
        first = parse_month(month, ctx.today())
    except BadMonth:
        first = ctx.today().replace(day=1)
    body = svc.export_csv(first, _chosen(_bar(page, svc, first)), page.t)
    db.commit()
    return _csv(body, f"expenses-{month_key(first)}.csv")


# ---- the form ----------------------------------------------------------------------------


@dataclass
class _Upload:
    """The receipt of one submit: chosen now, or kept from the refused attempt."""

    data: bytes | None = None
    token: str = ""


async def _upload(form: FormData, ctx: ClubContext, settings: Settings) -> _Upload:
    """A file chosen now wins; an unknown, foreign or expired token is ignored."""
    f = form.get(RECEIPT)
    data = await f.read() if isinstance(f, StarletteUpload) and f.filename else None
    token = str(form.get(f"{RECEIPT}_held") or "")
    if data is not None:
        # An empty file is an error of its own, not "no file".
        if token:
            release(settings.data_dir, ctx.club_id, ctx.actor.user_id, token)
        return _Upload(data)
    kept = held(settings.data_dir, ctx.club_id, ctx.actor.user_id, token) if token else None
    return _Upload(kept[0], token) if kept else _Upload()


def _keep(ctx: ClubContext, settings: Settings, upload: _Upload) -> dict[str, str] | None:
    """Keep the scan of a refused form for the next submit; a bad one is not kept."""
    if upload.data is None:
        return None
    try:
        data, ext = ExpenseService.check_receipt(upload.data)
    except ValidationFailed:
        return None
    token = upload.token or hold(settings, ctx.club_id, ctx.actor.user_id, data, ext)
    return {"token": token, "ext": ext} if token else None


def _form(
    page: Page,
    svc: ExpenseService,
    e: Expense | None,
    values: dict[str, Any],
    errors: dict[str, str] | None = None,
    kept: dict[str, str] | None = None,
    remove: bool = False,
) -> Response:
    options = [("", page.t.gettext("expenses.field.choose_category"))]
    for c in svc.categories():
        if c.is_active:
            options.append((c.id, c.name))
        elif e is not None and c.id == e.category_id:
            options.append((c.id, f"{c.name} ({page.t.gettext('expenses.category.off')})"))
    return page.render(
        "expenses/form.html",
        status_code=422 if errors else 200,
        e=e,
        v=values,
        errors=errors or {},
        options=options,
        currency=e.currency if e is not None else svc.currency,
        note_max=NOTE_MAX,
        money=fmt_money,
        today=page.today().isoformat(),
        kept=kept,
        remove=remove,
        receipt_url=receipt_url(e) if e is not None else None,
        back=_month_href(e) if e is not None else "/expenses",
        can_delete=e is not None and svc.can("delete"),
    )


def _month_href(e: Expense) -> str:
    return f"/expenses?month={month_key(e.spent_on)}"


@web.get("/expenses/new")
def new_page(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    svc = ExpenseService(db, ctx, perms)
    svc.require("create")
    svc.ensure_categories()
    db.commit()
    return _form(page, svc, None, {"spent_on": page.today().isoformat()})


async def _save(
    request: Request,
    page: Page,
    svc: ExpenseService,
    settings: Settings,
    e: Expense | None,
) -> Response:
    db, ctx = svc.session, svc.ctx
    form = await request.form()
    raw = {k: str(form.get(k) or "") for k in FIELDS}
    remove = form.get("receipt_remove") == "1"
    upload = await _upload(form, ctx, settings)
    try:
        if e is None:
            saved = svc.add(raw, upload.data)
        else:
            saved = svc.update(e, raw, upload.data, remove_receipt=remove)
    except ValidationFailed as exc:
        db.rollback()
        return _form(page, svc, e, raw, exc.errors, _keep(ctx, settings, upload), remove)
    db.commit()
    if upload.token:
        release(settings.data_dir, ctx.club_id, ctx.actor.user_id, upload.token)
    return redirect(_month_href(saved), flash=("success", "expenses.flash.saved"))


@web.post("/expenses/new")
async def create(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    svc = ExpenseService(db, ctx, perms)
    svc.require("create")
    return await _save(request, page, svc, settings, None)


# ---- categories (before "/expenses/{expense_id}") -----------------------------------------


def _categories_page(
    page: Page,
    svc: ExpenseService,
    values: dict[str, Any] | None = None,
    errors: dict[str, str] | None = None,
    row: str = "",
) -> Response:
    return page.render(
        "expenses/categories.html",
        status_code=422 if errors else 200,
        categories=svc.categories(),
        v=values or {},
        errors=errors or {},
        row=row,  # the id of the category the errors are about; "": the new one
        name_max=NAME_MAX,
    )


@web.get(CATEGORIES)
def categories_page(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    svc = ExpenseService(db, ctx, perms)
    svc.require("update")
    svc.ensure_categories()
    db.commit()
    return _categories_page(page, svc)


@web.post(CATEGORIES)
def category_create(
    page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms, name: str = Form("")
) -> Response:
    svc = ExpenseService(db, ctx, perms)
    svc.require("create")
    try:
        svc.add_category({"name": name})
    except ValidationFailed as exc:
        db.rollback()
        return _categories_page(page, svc, {"name": name}, exc.errors)
    db.commit()
    return redirect(CATEGORIES, flash=("success", "expenses.flash.category_added"))


@web.post(CATEGORIES + "/{category_id}")
def category_update(
    category_id: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    name: str = Form(""),
    sort_order: str = Form(""),
    is_active: str = Form(""),
) -> Response:
    svc = ExpenseService(db, ctx, perms)
    svc.require("update")
    obj = svc.category(category_id)
    raw = {"name": name, "sort_order": sort_order, "is_active": is_active == "1"}
    try:
        svc.update_category(obj, raw)
    except ValidationFailed as exc:
        db.rollback()
        return _categories_page(page, svc, raw, exc.errors, category_id)
    db.commit()
    return redirect(CATEGORIES, flash=("success", "expenses.flash.category_saved"))


# ---- one expense -------------------------------------------------------------------------


@web.get("/expenses/{expense_id}/edit")
def edit_page(
    expense_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = ExpenseService(db, ctx, perms)
    svc.require("update")
    e = svc.get(expense_id)
    values = {
        "spent_on": e.spent_on.isoformat(),
        "category_id": e.category_id,
        "amount": f"{e.amount:.2f}".replace(".", ","),
        "note": e.note or "",
    }
    return _form(page, svc, e, values)


@web.post("/expenses/{expense_id}/edit")
async def update(
    expense_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    svc = ExpenseService(db, ctx, perms)
    svc.require("update")
    return await _save(request, page, svc, settings, svc.get(expense_id))


@web.post("/expenses/{expense_id}/delete")
def delete(expense_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    svc = ExpenseService(db, ctx, perms)
    svc.require("delete")
    e = svc.get(expense_id)
    back = _month_href(e)
    svc.delete(e)
    db.commit()
    return redirect(back, flash=("success", "common.deleted"))


@web.get("/expenses/{expense_id}/receipt")
def receipt(
    expense_id: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    e = ExpenseService(db, ctx, perms).get(expense_id)
    ext = (e.receipt_key or "").rsplit(".", 1)[-1]
    response = file_response(
        storage,
        e.receipt_key,
        download_name=document_name(
            e.receipt_key, "expenses.file.receipt", e.spent_on.strftime("%d.%m.%Y")
        ),
        plain_name=f"receipt-{e.spent_on}.{ext}",
    )
    return record_download(db, request, response, "expense", e.id)


# ---- API ---------------------------------------------------------------------------------


def _out(e: Expense) -> ExpenseOut:
    return ExpenseOut(
        id=e.id,
        spent_on=e.spent_on,
        category_id=e.category_id,
        category=e.category.name,
        amount=e.amount,
        currency=e.currency,
        note=e.note,
        receipt_url=receipt_url(e, "/api/v1/expenses"),
    )


def _month_out(m: Month) -> MonthOut:
    return MonthOut(
        month=month_key(m.first),
        currency=m.currency,
        total=m.total,
        previous=m.previous,
        change=m.change,
        foreign=m.foreign,
        by_category=[
            CategoryTotalOut(category_id=c.category.id, category=c.category.name, amount=c.amount)
            for c in m.by_category
        ],
        expenses=[_out(e) for e in m.rows],
    )


def _api_month(svc: ExpenseService, month: str, category_id: str) -> Any:
    svc.require("read")
    if category_id:
        svc.category(category_id)  # 404 for one the club does not have
    try:
        return parse_month(month, svc.ctx.today())
    except BadMonth:
        raise ValidationFailed({"month": BAD_MONTH}) from None


def _of(category_id: str) -> ExpenseFilter:
    return ExpenseFilter((category_id,) if category_id else ())


@api.get("/expenses", response_model=MonthOut)
def api_month(
    db: DbSession, ctx: ClubCtx, perms: Perms, month: str = "", category_id: str = ""
) -> MonthOut:
    """The expenses of a month (``YYYY-MM``; default: the current one) with the total,
    the month before and the sums by category."""
    svc = ExpenseService(db, ctx, perms)
    first = _api_month(svc, month, category_id)
    return _month_out(svc.month(first, _of(category_id)))


@api.get("/expenses/export.csv", response_class=Response)
def api_csv(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    _confirmed: Confirmed,
    month: str = "",
    category_id: str = "",
) -> Response:
    """The month as CSV (UTF-8 with BOM, ``;``). Needs the write level."""
    svc = ExpenseService(db, ctx, perms)
    first = _api_month(svc, month, category_id)
    body = svc.export_csv(first, _of(category_id), page.t)
    db.commit()
    return _csv(body, f"expenses-{month_key(first)}.csv")


@api.get("/expenses/categories", response_model=list[CategoryOut])
def api_categories(db: DbSession, ctx: ClubCtx, perms: Perms) -> list[ExpenseCategory]:
    svc = ExpenseService(db, ctx, perms)
    svc.require("read")
    svc.ensure_categories()
    db.commit()
    return svc.categories()


@api.post("/expenses/categories", response_model=CategoryOut, status_code=201)
def api_category_create(
    body: CategoryIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> ExpenseCategory:
    obj = ExpenseService(db, ctx, perms).add_category(body.model_dump(exclude_unset=True))
    db.commit()
    return obj


@api.patch("/expenses/categories/{category_id}", response_model=CategoryOut)
def api_category_update(
    category_id: str, body: CategoryIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> ExpenseCategory:
    svc = ExpenseService(db, ctx, perms)
    svc.require("update")
    obj = svc.update_category(svc.category(category_id), body.model_dump(exclude_unset=True))
    db.commit()
    return obj


@api.post("/expenses", response_model=ExpenseOut, status_code=201)
def api_create(body: ExpenseIn, db: DbSession, ctx: ClubCtx, perms: Perms) -> ExpenseOut:
    e = ExpenseService(db, ctx, perms).add(body.model_dump(exclude_unset=True))
    db.commit()
    return _out(e)


@api.get("/expenses/{expense_id}", response_model=ExpenseOut)
def api_get(expense_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> ExpenseOut:
    return _out(ExpenseService(db, ctx, perms).get(expense_id))


@api.patch("/expenses/{expense_id}", response_model=ExpenseOut)
def api_update(
    expense_id: str, body: ExpenseIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> ExpenseOut:
    svc = ExpenseService(db, ctx, perms)
    svc.require("update")
    e = svc.update(svc.get(expense_id), body.model_dump(exclude_unset=True))
    db.commit()
    return _out(e)


@api.delete("/expenses/{expense_id}", status_code=204)
def api_delete(expense_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    """Administrators only; the expense can be restored from the deleted records."""
    svc = ExpenseService(db, ctx, perms)
    svc.require("delete")
    svc.delete(svc.get(expense_id))
    db.commit()
    return Response(status_code=204)


@api.get("/expenses/{expense_id}/receipt", response_class=Response)
def api_receipt(
    expense_id: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    """The scan of the receipt (404 when there is none)."""
    return receipt(expense_id, request, db, ctx, perms, storage)


@api.post("/expenses/{expense_id}/receipt", response_model=ExpenseOut, status_code=201)
async def api_receipt_upload(
    expense_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, file: UploadFile = File(...)
) -> ExpenseOut:
    """Attach a scan (JPEG, PNG, WebP or PDF); a previous one is replaced."""
    svc = ExpenseService(db, ctx, perms)
    svc.require("update")
    e = svc.update(svc.get(expense_id), {}, await file.read())
    db.commit()
    return _out(e)


@api.delete("/expenses/{expense_id}/receipt", status_code=204)
def api_receipt_delete(expense_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    svc = ExpenseService(db, ctx, perms)
    svc.require("update")
    svc.update(svc.get(expense_id), {}, remove_receipt=True)
    db.commit()
    return Response(status_code=204)
