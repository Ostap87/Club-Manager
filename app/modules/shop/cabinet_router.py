"""The shop in the personal cabinet ("/my/shop": the catalogue, an item, the account's
own requests) and its API under "/api/v1/my/shop". Ownership through ``PortalService``;
closed when the cabinets are off."""

from __future__ import annotations

from datetime import datetime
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
from app.core.web.templating import PageDep, redirect
from app.modules.portal.pages import choose
from app.modules.portal.service import PortalService, cabinets_on
from app.modules.shop.cabinet import OPEN_MAX, QUANTITY_MAX, CabinetShop
from app.modules.shop.filters import catalogue_bar
from app.modules.shop.models import ShopItem, ShopOrder
from app.modules.shop.router import AVAILABILITY_BADGE, STATUS_BADGE

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/my/shop", tags=["shop: cabinet"])

ORDER_FIELDS = ("athlete_id", "size", "quantity", "note")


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


def _common(shop: CabinetShop) -> dict[str, Any]:
    return {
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
        orderable=item.availability != "out" and bool(for_whom),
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


@web.post("/my/shop/items/{item_id}/order", dependencies=CABINET)
async def my_order_create(
    item_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx
) -> Response:
    shop = CabinetShop(db, ctx)
    item = shop.item(item_id)
    form = await request.form()
    raw = {k: str(form.get(k) or "") for k in ORDER_FIELDS}
    try:
        shop.request(item, raw)
    except ValidationFailed as exc:
        db.rollback()
        return _item_page(page, shop, item, raw, exc.errors)
    db.commit()
    return redirect("/my/shop/orders", flash=("success", "shop.cabinet.flash.requested"))


@web.get("/my/shop/orders", dependencies=CABINET)
def my_orders(page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    shop = CabinetShop(db, ctx)
    orders = shop.orders()
    names = {m.athlete.id: m.athlete.first_name for m in shop.mine()}
    return page.render(  # type: ignore[no-any-return]
        "shop/my_orders.html",
        orders=orders,
        names=names,
        open_max=OPEN_MAX,
        **_common(shop),
    )


@web.post("/my/shop/orders/{order_id}/cancel", dependencies=CABINET)
def my_order_cancel(order_id: str, db: DbSession, ctx: ClubCtx) -> Response:
    shop = CabinetShop(db, ctx)
    try:
        shop.cancel(shop.order(order_id))
    except ValidationFailed as exc:
        db.rollback()
        return redirect("/my/shop/orders", flash=("error", next(iter(exc.errors.values()))))
    db.commit()
    return redirect("/my/shop/orders", flash=("success", "shop.cabinet.flash.cancelled"))


# ---- API ------------------------------------------------------------------------------


class MyItemOut(BaseModel):
    id: str
    name: str
    category: str
    description: str | None
    price: Decimal | None
    currency: str
    sizes: list[str]
    availability: str
    photo_url: str | None
    thumb_url: str | None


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
    note: str | None
    created_at: datetime


def _item_out(item: ShopItem) -> MyItemOut:
    return MyItemOut(
        id=item.id,
        name=item.name,
        category=item.category,
        description=item.description,
        price=item.price,
        currency=item.currency,
        sizes=item.size_list,
        availability=item.availability,
        photo_url=my_photo_url(item),
        thumb_url=my_photo_url(item, "thumb"),
    )


def _order_out(o: ShopOrder) -> MyOrderOut:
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
        note=o.note,
        created_at=o.created_at,
    )


@api.get("/items", dependencies=CABINET)
def api_my_items(db: DbSession, ctx: ClubCtx, category: str = "") -> list[MyItemOut]:
    """The active catalogue."""
    return [_item_out(i) for i in CabinetShop(db, ctx).items(category)]


@api.get("/items/{item_id}", dependencies=CABINET)
def api_my_item(item_id: str, db: DbSession, ctx: ClubCtx) -> MyItemOut:
    return _item_out(CabinetShop(db, ctx).item(item_id))


@api.get("/orders", dependencies=CABINET)
def api_my_orders(db: DbSession, ctx: ClubCtx) -> list[MyOrderOut]:
    """The account's own requests for its athletes, newest first."""
    return [_order_out(o) for o in CabinetShop(db, ctx).orders()]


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
