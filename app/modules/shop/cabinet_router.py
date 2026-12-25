"""The shop in the personal cabinet ("/my/shop": the catalogue, an item, the account's
own requests) and its API under "/api/v1/my/shop". Ownership through ``PortalService``;
closed when the cabinets are off."""

from __future__ import annotations

from collections.abc import Collection
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from app.core.auth.deps import ClubCtx, DbSession
from app.core.errors import ValidationFailed
from app.core.models import Role
from app.core.money import fmt_money
from app.core.storage import StorageDep, file_response
from app.core.web.release import ReleasingRoute
from app.core.web.templating import PageDep, redirect
from app.modules.portal.pages import choose
from app.modules.portal.service import PortalService, cabinets_on
from app.modules.shop.basket import (
    LINES_MAX,
    Asked,
    seen_lines,
    totals,
    typed_quantities,
    with_line,
)
from app.modules.shop.cabinet import OPEN_MAX, QUANTITY_MAX, CabinetShop
from app.modules.shop.filters import catalogue_bar
from app.modules.shop.gallery import Gallery
from app.modules.shop.models import OUT, ShopItem, ShopOrder, ShopPhoto
from app.modules.shop.router import AVAILABILITY_BADGE, STATUS_BADGE, chart_columns
from app.modules.shop.stock import size_views

web = APIRouter(include_in_schema=False, route_class=ReleasingRoute)
api = APIRouter(prefix="/my/shop", tags=["shop: cabinet"], route_class=ReleasingRoute)

ORDER_FIELDS = ("athlete_id", "size", "quantity", "note")
BASKET = "/my/shop/basket"


def _cabinet_only(db: DbSession, ctx: ClubCtx) -> None:
    """The cabinet's shop exists only while the cabinets do, and only for an account
    of a person (athlete or parent); the staff has its own shop pages."""
    if not cabinets_on(db, ctx.club_id) or ctx.actor.role != Role.ATHLETE:
        raise HTTPException(status_code=404)


CABINET = [Depends(_cabinet_only)]


def my_photo_url(item: ShopItem, size: str = "") -> str | None:
    if not item.photo_key:
        return None
    version = (item.photo_thumb_key or item.photo_key).rsplit("/", 1)[-1].split(".")[0][-8:]
    return f"/my/shop/items/{item.id}/photo?v={version}" + ("&size=thumb" if size else "")


def my_more_photo_url(photo: ShopPhoto, size: str = "") -> str:
    return f"/my/shop/items/{photo.item_id}/photos/{photo.id}" + ("?size=thumb" if size else "")


def _common(shop: CabinetShop) -> dict[str, Any]:
    return {
        "basket_count": shop.basket().count(),
        "more_photo_url": my_more_photo_url,
        "money": fmt_money,
        "photo_url": my_photo_url,
        "availability_badge": AVAILABILITY_BADGE,
        "status_badge": STATUS_BADGE,
        "mine": shop.mine(),
    }


# ---- pages ----------------------------------------------------------------------------


@web.get("/my/shop", dependencies=CABINET)
def my_catalogue(request: Request, page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    shop = CabinetShop(db, ctx)
    bar = catalogue_bar(request, page.t, "my_shop", "/my/shop", shop.categories())
    pager = bar.paginate(
        shop.items(bar.one("category"), q=bar.q, availability=bar.one("availability"))
    )
    return page.render(  # type: ignore[no-any-return]
        "shop/my.html", items=pager.rows, pager=pager, bar=bar, **_common(shop)
    )


def _item_page(
    page: Any, shop: CabinetShop, item: ShopItem, values: dict[str, Any], errors: dict
) -> Response:
    for_whom = shop.for_whom()
    return page.render(  # type: ignore[no-any-return]
        "shop/my_item.html",
        status_code=422 if errors else 200,
        item=item,
        orderable=item.state != OUT and bool(for_whom),
        sizes=size_views(item, shop.today),
        chart=chart_columns(item),
        for_whom=for_whom,
        v=values,
        errors=errors,
        quantity_max=QUANTITY_MAX,
        **_common(shop),
    )


@web.get("/my/shop/items/{item_id}", dependencies=CABINET)
def my_item(item_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, a: str = "") -> Response:
    shop = CabinetShop(db, ctx)
    current = choose(page, PortalService(db, ctx).mine(ctx.today()), a)
    chosen = current.athlete.id if current is not None else ""
    return _item_page(page, shop, shop.item(item_id), {"quantity": "1", "athlete_id": chosen}, {})


@web.get("/my/shop/items/{item_id}/photo", dependencies=CABINET)
def my_item_photo(
    item_id: str, db: DbSession, ctx: ClubCtx, storage: StorageDep, size: str = ""
) -> Response:
    item = CabinetShop(db, ctx).item(item_id)
    return file_response(storage, item.photo_thumb_key if size == "thumb" else item.photo_key)


@web.get("/my/shop/items/{item_id}/photos/{photo_id}", dependencies=CABINET)
def my_more_photo(
    item_id: str, photo_id: str, db: DbSession, ctx: ClubCtx, storage: StorageDep, size: str = ""
) -> Response:
    photo = Gallery.photo(CabinetShop(db, ctx).item(item_id), photo_id)
    return file_response(storage, photo.photo_thumb_key if size == "thumb" else photo.photo_key)


@web.post("/my/shop/items/{item_id}/order", dependencies=CABINET)
async def my_order_create(
    item_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx
) -> Response:
    shop = CabinetShop(db, ctx)
    item = shop.item(item_id)
    form = await request.form()
    raw = {k: str(form.get(k) or "") for k in ORDER_FIELDS}
    to_basket = bool(form.get("to_basket"))
    try:
        if to_basket:
            shop.basket().add(item, raw["size"], raw["quantity"])
        else:
            shop.request(item, raw)
    except ValidationFailed as exc:
        db.rollback()
        return _item_page(page, shop, item, raw, exc.errors)
    db.commit()
    if to_basket:
        return redirect(BASKET, flash=("success", "shop.flash.in_basket"))
    return redirect("/my/shop/orders", flash=("success", "shop.cabinet.flash.requested"))


def _basket_page(
    page: Any,
    shop: CabinetShop,
    values: dict[str, str],
    errors: dict[str, str],
    typed: dict[str, str] | None = None,
) -> Response:
    lines = shop.basket().lines()
    errors = with_line(errors)
    return page.render(  # type: ignore[no-any-return]
        "shop/my_basket.html",
        status_code=422 if errors else 200,
        lines=lines,
        seen=seen_lines(lines),
        typed=typed or {},
        sums=totals([(x.total, x.item.currency) for x in lines]),
        for_whom=shop.for_whom(),
        quantity_max=QUANTITY_MAX,
        v=values,
        errors=errors,
        **_common(shop),
    )


@web.get("/my/shop/basket", dependencies=CABINET)
def my_basket(page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    return _basket_page(page, CabinetShop(db, ctx), {}, {})


@web.post("/my/shop/basket", dependencies=CABINET)
async def my_basket_place(request: Request, page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    shop = CabinetShop(db, ctx)
    form = await request.form()
    raw = {k: str(form.get(k) or "") for k in ("athlete_id", "note")}
    typed = typed_quantities(form)
    seen = form.get("seen")
    try:
        shop.place(shop.basket().take(typed, None if seen is None else str(seen)), raw)
    except ValidationFailed as exc:
        db.rollback()
        return _basket_page(page, shop, raw, exc.errors, typed)
    db.commit()
    return redirect("/my/shop/orders", flash=("success", "shop.cabinet.flash.requested"))


@web.get("/my/shop/basket/lines", dependencies=CABINET)
def my_basket_lines_again() -> Response:
    """The address a counted page was left at: opened again it is the basket."""
    return redirect(BASKET)


@web.post("/my/shop/basket/lines", dependencies=CABINET)
async def my_basket_lines(request: Request, page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    """Count the sum again with the numbers typed; the rest of the form stays as typed."""
    shop = CabinetShop(db, ctx)
    form = await request.form()
    raw = {k: str(form.get(k) or "") for k in ("athlete_id", "note")}
    typed = typed_quantities(form)
    try:
        shop.basket().change(typed)
    except ValidationFailed as exc:
        db.rollback()
        return _basket_page(page, shop, raw, exc.errors, typed)
    db.commit()
    return _basket_page(page, shop, raw, {})


@web.post("/my/shop/basket/lines/{line_id}/remove", dependencies=CABINET)
def my_basket_line_remove(line_id: str, db: DbSession, ctx: ClubCtx) -> Response:
    CabinetShop(db, ctx).basket().remove(line_id)
    db.commit()
    return redirect(BASKET)


@web.get("/my/shop/orders", dependencies=CABINET)
def my_orders(page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    shop = CabinetShop(db, ctx)
    groups = shop.groups()
    names = {m.athlete.id: m.athlete.first_name for m in shop.mine()}
    return page.render(  # type: ignore[no-any-return]
        "shop/my_orders.html",
        groups=groups,
        is_own=shop.is_own,
        parents_pay=shop.parents_pay(),
        sums=lambda rows: totals([(o.total, o.currency) for o in rows]),
        names=names,
        open_max=OPEN_MAX,
        **_common(shop),
    )


@web.post("/my/shop/orders/{order_id}/cancel", dependencies=CABINET)
async def my_order_cancel(order_id: str, request: Request, db: DbSession, ctx: ClubCtx) -> Response:
    """One thing; with ``together`` everything asked for with it that is still new."""
    shop = CabinetShop(db, ctx)
    together = bool((await request.form()).get("together"))
    try:
        order = shop.order(order_id)
        if together:
            shop.cancel_together(order)
        else:
            shop.cancel(order)
    except ValidationFailed as exc:
        db.rollback()
        return redirect("/my/shop/orders", flash=("error", next(iter(exc.errors.values()))))
    db.commit()
    return redirect("/my/shop/orders", flash=("success", "shop.cabinet.flash.cancelled"))


# ---- API ------------------------------------------------------------------------------


class MySizeOut(BaseModel):
    name: str
    availability: str = Field(description="in_stock | to_order | out")
    expected_on: date | None = Field(description="About when it should arrive; never a past day")
    height: str | None
    weight: str | None
    ounces: str | None


class MyItemOut(BaseModel):
    id: str
    name: str
    category: str
    description: str | None
    price: Decimal | None
    currency: str
    sizes: list[str]
    size_rows: list[MySizeOut]
    availability: str
    expected_on: date | None
    photo_url: str | None
    thumb_url: str | None
    photo_urls: list[str] = Field(description="The photos besides the main one")


class MyLineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str
    size: str | None = None
    quantity: int = Field(default=1, ge=1, le=QUANTITY_MAX)


class MyTogetherIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lines: list[MyLineIn] = Field(min_length=1, max_length=LINES_MAX)
    athlete_id: str | None = None
    note: str | None = None


class MyOrderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str
    athlete_id: str | None = Field(
        default=None, description="One of the account's athletes; optional when it has one"
    )
    size: str | None = None
    quantity: int = Field(default=1, ge=1, le=QUANTITY_MAX)
    note: str | None = None


class MyOrderOut(BaseModel):
    id: str
    item_id: str | None
    item_name: str
    athlete_id: str | None
    size: str | None
    quantity: int
    price: Decimal | None
    currency: str
    status: str
    paid: bool | None = Field(description="None: a minor's own cabinet, the parents see it")
    basket_id: str | None = Field(description="The same for the things asked for together")
    own: bool = Field(description="Asked for by this account; else by the club or the child")
    note: str | None
    created_at: datetime


def _item_out(item: ShopItem, today: date) -> MyItemOut:
    return MyItemOut(
        id=item.id,
        name=item.name,
        category=item.category,
        description=item.description,
        price=item.price,
        currency=item.currency,
        sizes=item.size_list,
        size_rows=[
            MySizeOut(
                name=v.name,
                availability=v.state,
                expected_on=v.expected,
                height=v.row.height,
                weight=v.row.weight,
                ounces=v.row.ounces,
            )
            for v in size_views(item, today)
        ],
        availability=item.state,
        expected_on=item.expected(today),
        photo_url=my_photo_url(item),
        thumb_url=my_photo_url(item, "thumb"),
        photo_urls=[my_more_photo_url(p) for p in item.more_photos],
    )


def _order_out(o: ShopOrder, own: bool = True, parents_pay: Collection[str] = ()) -> MyOrderOut:
    return MyOrderOut(
        id=o.id,
        item_id=o.item_id,
        item_name=o.item_name,
        athlete_id=o.athlete_id,
        size=o.size,
        quantity=o.quantity,
        price=o.price,
        currency=o.currency,
        status=o.status,
        paid=None if o.athlete_id in parents_pay else o.paid,
        basket_id=o.basket_id,
        own=own,
        note=o.note if own else None,
        created_at=o.created_at,
    )


@api.get("/items", dependencies=CABINET)
def api_my_items(db: DbSession, ctx: ClubCtx, category: str = "") -> list[MyItemOut]:
    """The active catalogue."""
    shop = CabinetShop(db, ctx)
    return [_item_out(i, shop.today) for i in shop.items(category)]


@api.get("/items/{item_id}", dependencies=CABINET)
def api_my_item(item_id: str, db: DbSession, ctx: ClubCtx) -> MyItemOut:
    shop = CabinetShop(db, ctx)
    return _item_out(shop.item(item_id), shop.today)


@api.get("/orders", dependencies=CABINET)
def api_my_orders(db: DbSession, ctx: ClubCtx) -> list[MyOrderOut]:
    """The account's own requests for its athletes, what the club recorded for them and,
    for a parent, what the child's own account asked for; newest first."""
    shop = CabinetShop(db, ctx)
    hidden = shop.parents_pay()
    return [_order_out(o, shop.is_own(o), hidden) for o in shop.orders()]


@api.post("/orders/together", status_code=201, dependencies=CABINET)
def api_my_orders_create(body: MyTogetherIn, db: DbSession, ctx: ClubCtx) -> list[MyOrderOut]:
    """Several things for one athlete, all or none; one request for the limits."""
    shop = CabinetShop(db, ctx)
    asked = [Asked(shop.item(x.item_id), x.size or "", x.quantity) for x in body.lines]
    orders = shop.place(asked, body.model_dump(exclude={"lines"}))
    db.commit()
    return [_order_out(o) for o in orders]


@api.post("/orders", status_code=201, dependencies=CABINET)
def api_my_order_create(body: MyOrderIn, db: DbSession, ctx: ClubCtx) -> MyOrderOut:
    """Ask for an item for one of the account's athletes who trains now (at most 10
    open requests and 20 requests in 24 hours; the same item, size and athlete while a
    request is still new is refused)."""
    shop = CabinetShop(db, ctx)
    order = shop.request(shop.item(body.item_id), body.model_dump(exclude={"item_id"}))
    db.commit()
    return _order_out(order)


@api.post("/orders/{order_id}/cancel", dependencies=CABINET)
def api_my_order_cancel(order_id: str, db: DbSession, ctx: ClubCtx) -> MyOrderOut:
    """Withdraw a request that is still new."""
    shop = CabinetShop(db, ctx)
    order = shop.cancel(shop.order(order_id))
    db.commit()
    return _order_out(order)
