"""Shop pages ("/shop": the catalogue, an item, the orders) and the API."""

from __future__ import annotations

from collections import Counter
from typing import Annotated, Any

from fastapi import APIRouter, File, Query, Request, UploadFile
from fastapi.responses import Response
from starlette.datastructures import FormData
from starlette.datastructures import UploadFile as StarletteUpload

from app.core.auth.deps import ClubCtx, DbSession, Perms, SettingsDep
from app.core.errors import ValidationFailed
from app.core.money import CURRENCIES, fmt_money
from app.core.saved_filters import address
from app.core.storage import StorageDep, file_response
from app.core.web.templating import PageDep, redirect
from app.modules.shop.filters import catalogue_bar, orders_bar
from app.modules.shop.models import ShopItem
from app.modules.shop.schemas import ItemIn, ItemOut, OrderIn, OrderOut, OrderPatch
from app.modules.shop.service import (
    AVAILABILITY,
    CATEGORIES,
    ITEM,
    OPEN,
    ORDER,
    PAGE,
    STATUSES,
    OrderRow,
    ShopService,
)

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["shop"])

ITEM_FIELDS = (
    "code",
    "name",
    "category",
    "description",
    "price",
    "currency",
    "sizes",
    "availability",
    "sort_order",
)
ORDER_FIELDS = ("athlete_id", "customer", "size", "quantity", "note")
ORDER_TABS = ("open", *STATUSES, "all")
AVAILABILITY_BADGE = {"in_stock": "badge-success", "to_order": "badge-accent", "out": "badge-muted"}
STATUS_BADGE = {
    "new": "badge-warning",
    "ordered": "badge-accent",
    "ready": "badge-success",
    "issued": "badge-muted",
    "cancelled": "badge-muted",
}


def _svc(db: Any, ctx: Any, perms: Any, storage: Any = None, settings: Any = None) -> ShopService:
    return ShopService(
        db, ctx, perms, storage, settings.max_upload_mb if settings is not None else 15
    )


def _orders_access(perms: Any, action: str = "read") -> None:
    """Orders are a part of the catalogue: its read level is needed as well."""
    perms.require(f"{ITEM}.read")
    perms.require(f"{ORDER}.{action}")


async def _file(form: FormData, name: str) -> bytes | None:
    f = form.get(name)
    if isinstance(f, StarletteUpload) and f.filename:
        return (await f.read()) or None
    return None


def photo_url(item: ShopItem, size: str = "") -> str | None:
    if not item.photo_key:
        return None
    # The key changes with every upload: the address does too, so browsers reload it.
    version = (item.photo_thumb_key or item.photo_key).rsplit("/", 1)[-1].split(".")[0][-8:]
    return f"/shop/items/{item.id}/photo?v={version}" + ("&size=thumb" if size else "")


def _common(svc: ShopService) -> dict[str, Any]:
    return {
        "money": fmt_money,
        "photo_url": photo_url,
        "availability_badge": AVAILABILITY_BADGE,
        "can_manage": svc.can_manage(),
        "can_order": svc.can_order(),
        "can_see_orders": svc.perms.can(f"{ORDER}.read"),
    }


# ---- catalogue ------------------------------------------------------------------------


@web.get("/shop")
def catalogue(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{ITEM}.read")
    svc = _svc(db, ctx, perms)
    manages = svc.can_manage()
    everything = manages and request.query_params.get("show") == "all"
    used = svc.categories(include_inactive=everything)
    bar = catalogue_bar(request, page.t, "shop", "/shop", used, manages=manages)
    pager = bar.paginate(
        svc.items(
            category=bar.one("category"),
            include_inactive=everything,
            q=bar.q,
            availability=bar.one("availability"),
        )
    )
    return page.render(
        "shop/catalogue.html", items=pager.rows, pager=pager, bar=bar, **_common(svc)
    )


def _item_form(
    page: Any, svc: ShopService, item: ShopItem | None, values: dict[str, Any], errors: dict
) -> Response:
    return page.render(  # type: ignore[no-any-return]
        "shop/form.html",
        status_code=422 if errors else 200,
        item=item,
        v=values,
        errors=errors,
        categories=CATEGORIES,
        availabilities=AVAILABILITY,
        currencies=CURRENCIES,
        **_common(svc),
    )


def _item_values(item: ShopItem) -> dict[str, Any]:
    values: dict[str, Any] = {k: getattr(item, k) for k in ITEM_FIELDS}
    values["price"] = "" if item.price is None else f"{item.price:.2f}".replace(".", ",")
    values["is_active"] = item.is_active
    return values


@web.get("/shop/items/new")
def item_new(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(f"{ITEM}.create")
    start = {"category": "other", "currency": "UAH", "availability": "to_order", "sort_order": 0}
    return _item_form(page, _svc(db, ctx, perms), None, start, {})


async def _save_item(
    request: Request, svc: ShopService, item: ShopItem | None
) -> tuple[ShopItem | None, dict[str, Any], dict[str, str]]:
    form = await request.form()
    raw: dict[str, Any] = {k: str(form.get(k) or "") for k in ITEM_FIELDS}
    if item is not None:
        raw["is_active"] = bool(form.get("is_active"))
    try:
        saved = svc.save_item(
            raw,
            item,
            photo=await _file(form, "photo"),
            remove_photo=form.get("photo_remove") == "1",
        )
    except ValidationFailed as exc:
        return None, raw, exc.errors
    return saved, raw, {}


@web.post("/shop/items/new")
async def item_create(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    perms.require(f"{ITEM}.create")
    svc = _svc(db, ctx, perms, storage, settings)
    saved, raw, errors = await _save_item(request, svc, None)
    if saved is None:
        db.rollback()
        return _item_form(page, svc, None, raw, errors)
    db.commit()
    return redirect(f"/shop/items/{saved.id}", flash=("success", "shop.flash.item_created"))


def _item_page(
    page: Any, svc: ShopService, item: ShopItem, values: dict[str, Any], errors: dict
) -> Response:
    can_order = svc.can_order() and item.is_active and item.availability != "out"
    return page.render(  # type: ignore[no-any-return]
        "shop/item.html",
        status_code=422 if errors else 200,
        item=item,
        athletes=svc.athletes() if can_order else [],
        orderable=can_order,
        v=values,
        errors=errors,
        **_common(svc),
    )


@web.get("/shop/items/{item_id}")
def item_page(item_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(f"{ITEM}.read")
    svc = _svc(db, ctx, perms)
    return _item_page(page, svc, svc.visible_item(item_id), {"quantity": "1"}, {})


@web.get("/shop/items/{item_id}/photo")
def item_photo(
    item_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, storage: StorageDep, size: str = ""
) -> Response:
    perms.require(f"{ITEM}.read")
    item = _svc(db, ctx, perms).visible_item(item_id)
    return file_response(storage, item.photo_thumb_key if size == "thumb" else item.photo_key)


@web.get("/shop/items/{item_id}/edit")
def item_edit(item_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(f"{ITEM}.update")
    svc = _svc(db, ctx, perms)
    item = svc.item(item_id)
    return _item_form(page, svc, item, _item_values(item), {})


@web.post("/shop/items/{item_id}/edit")
async def item_update(
    item_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    perms.require(f"{ITEM}.update")
    svc = _svc(db, ctx, perms, storage, settings)
    item = svc.item(item_id)
    saved, raw, errors = await _save_item(request, svc, item)
    if saved is None:
        db.rollback()
        return _item_form(page, svc, item, raw, errors)
    db.commit()
    return redirect(f"/shop/items/{item.id}", flash=("success", "shop.flash.item_saved"))


# ---- orders ---------------------------------------------------------------------------


@web.post("/shop/items/{item_id}/order")
async def order_create(
    item_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    _orders_access(perms, "create")
    svc = _svc(db, ctx, perms)
    item = svc.visible_item(item_id)
    form = await request.form()
    raw = {k: str(form.get(k) or "") for k in ORDER_FIELDS}
    try:
        svc.create_order(item, raw)
    except ValidationFailed as exc:
        db.rollback()
        if "item_id" in exc.errors:  # taken off or sold out while the page was open
            return redirect(f"/shop/items/{item.id}", flash=("error", exc.errors["item_id"]))
        return _item_page(page, svc, item, raw, exc.errors)
    db.commit()
    back = "/shop/orders" if perms.can(f"{ORDER}.read") else f"/shop/items/{item.id}"
    return redirect(back, flash=("success", "shop.flash.ordered"))


@web.get("/shop/orders")
def orders_page(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    status: str = "open",
) -> Response:
    _orders_access(perms)
    svc = _svc(db, ctx, perms)
    status = status if status in ORDER_TABS else "open"
    bar = orders_bar(request, page.t, status)
    found = svc.find_orders(q=bar.q, paid=bar.one("paid"), days=bar.days("ordered"))
    wanted = {"open": OPEN, "all": STATUSES}.get(status, (status,))
    pager = bar.paginate([order_id for order_id, now in found if now in wanted])
    return page.render(
        "shop/orders.html",
        rows=svc.orders_by_ids(pager.rows),
        pager=pager,
        bar=bar,
        counts=svc.summed(Counter(now for _id, now in found)),
        status=status,
        tabs=ORDER_TABS,
        statuses=STATUSES,
        status_badge=STATUS_BADGE,
        can_update=perms.can(f"{ORDER}.update"),
        can_open_athlete=perms.can("athlete.core.read"),
        **_common(svc),
    )


@web.post("/shop/orders/{order_id}")
async def order_update(
    order_id: str, request: Request, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    _orders_access(perms, "update")
    svc = _svc(db, ctx, perms)
    order = svc.order(order_id)
    form = await request.form()
    tab = str(form.get("tab") or "open")
    # Back to the same list: its tab, its filters and its page.
    query = str(form.get("query") or f"status={tab if tab in ORDER_TABS else 'open'}")
    number = str(form.get("page") or "")
    if number == "all" or (number.isascii() and number.isdigit() and len(number) < 10):
        query += f"&page={number}"
    back = address("orders", query)
    raw = {"status": form.get("status"), "paid": bool(form.get("paid")), "note": form.get("note")}
    try:
        svc.update_order(order, raw)
    except ValidationFailed as exc:
        db.rollback()
        return redirect(back, flash=("error", next(iter(exc.errors.values()))))
    db.commit()
    return redirect(back, flash=("success", "shop.flash.order_saved"))


# ---- API ------------------------------------------------------------------------------


def _item_out(item: ShopItem) -> ItemOut:
    return ItemOut(
        id=item.id,
        code=item.code,
        name=item.name,
        category=item.category,
        description=item.description,
        price=item.price,
        currency=item.currency,
        sizes=item.size_list,
        availability=item.availability,
        is_active=item.is_active,
        sort_order=item.sort_order,
        photo_url=photo_url(item),
        thumb_url=photo_url(item, "thumb"),
    )


def _order_out(row: OrderRow) -> OrderOut:
    o = row.order
    return OrderOut(
        id=o.id,
        item_id=o.item_id,
        item_name=o.item_name,
        athlete_id=o.athlete_id,
        athlete_name=row.athlete.full_name if row.athlete is not None else None,
        customer=o.customer,
        size=o.size,
        quantity=o.quantity,
        price=o.price,
        total=o.total,
        currency=o.currency,
        status=o.status,
        paid=o.paid,
        note=o.note,
        from_cabinet=row.from_cabinet,
        created_at=o.created_at,
    )


@api.get("/shop/items", response_model=list[ItemOut])
def api_items(
    db: DbSession, ctx: ClubCtx, perms: Perms, category: str = "", inactive: bool = False
) -> list[ItemOut]:
    """The catalogue. ``inactive`` (also the items taken off it) needs the write level."""
    perms.require(f"{ITEM}.read")
    svc = _svc(db, ctx, perms)
    items = svc.items(category=category, include_inactive=inactive and svc.can_manage())
    return [_item_out(i) for i in items]


@api.post("/shop/items", response_model=ItemOut, status_code=201)
def api_item_create(body: ItemIn, db: DbSession, ctx: ClubCtx, perms: Perms) -> ItemOut:
    perms.require(f"{ITEM}.create")
    item = _svc(db, ctx, perms).save_item(body.model_dump(exclude_unset=True))
    db.commit()
    return _item_out(item)


@api.get("/shop/items/{item_id}", response_model=ItemOut)
def api_item(item_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> ItemOut:
    perms.require(f"{ITEM}.read")
    return _item_out(_svc(db, ctx, perms).visible_item(item_id))


@api.patch("/shop/items/{item_id}", response_model=ItemOut)
def api_item_update(
    item_id: str, body: ItemIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> ItemOut:
    """Change the fields that are sent. ``is_active: false`` takes the item off the
    catalogue (nothing is deleted); ``price: ""`` means "ask for the price"."""
    perms.require(f"{ITEM}.update")
    svc = _svc(db, ctx, perms)
    item = svc.save_item(body.model_dump(exclude_unset=True), svc.item(item_id))
    db.commit()
    return _item_out(item)


@api.put("/shop/items/{item_id}/photo", response_model=ItemOut)
async def api_item_photo(
    item_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
    file: UploadFile = File(...),
) -> ItemOut:
    """Upload the photo (JPEG, PNG or WebP); it is cut to a square and re-encoded."""
    perms.require(f"{ITEM}.update")
    svc = _svc(db, ctx, perms, storage, settings)
    item = svc.save_item({}, svc.item(item_id), photo=await file.read())
    db.commit()
    return _item_out(item)


@api.delete("/shop/items/{item_id}/photo", response_model=ItemOut)
def api_item_photo_delete(
    item_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, storage: StorageDep
) -> ItemOut:
    perms.require(f"{ITEM}.update")
    svc = _svc(db, ctx, perms, storage)
    item = svc.save_item({}, svc.item(item_id), remove_photo=True)
    db.commit()
    return _item_out(item)


@api.get("/shop/orders", response_model=list[OrderOut])
def api_orders(
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    status: str = "",
    limit: Annotated[int, Query(ge=1, le=500)] = PAGE,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[OrderOut]:
    """Order requests the caller may see, the newest first. ``status``: one status, or
    ``open`` for those still to be handled (new, ordered, ready). ``limit`` and
    ``offset`` page through them."""
    _orders_access(perms)
    rows = _svc(db, ctx, perms).orders(status=status, limit=limit, offset=offset)
    return [_order_out(r) for r in rows]


@api.post("/shop/orders", response_model=OrderOut, status_code=201)
def api_order_create(body: OrderIn, db: DbSession, ctx: ClubCtx, perms: Perms) -> OrderOut:
    """Record a request to order an item for an athlete or for a named person."""
    _orders_access(perms, "create")
    svc = _svc(db, ctx, perms)
    item = svc.visible_item(body.item_id)
    order = svc.create_order(item, body.model_dump(exclude={"item_id"}))
    db.commit()
    return _order_out(svc.row(order))


@api.patch("/shop/orders/{order_id}", response_model=OrderOut)
def api_order_update(
    order_id: str, body: OrderPatch, db: DbSession, ctx: ClubCtx, perms: Perms
) -> OrderOut:
    _orders_access(perms, "update")
    svc = _svc(db, ctx, perms)
    order = svc.update_order(svc.order(order_id), body.model_dump(exclude_unset=True))
    db.commit()
    return _order_out(svc.row(order))
