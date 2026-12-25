"""Sizes and the number left ("/shop/items/<id>/stock"): goods that arrived, corrections
with a reason, what is awaited, the table of sizes; and the same in the API. The write
level of the catalogue."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.core.auth.deps import ClubCtx, DbSession, Perms
from app.core.errors import ValidationFailed
from app.core.models import User
from app.core.tenancy import NotFound
from app.core.web.release import ReleasingRoute
from app.core.web.templating import PageDep, redirect
from app.modules.shop.models import ShopItem
from app.modules.shop.router import AVAILABILITY_BADGE, SizeOut, size_out
from app.modules.shop.service import ITEM, ShopService
from app.modules.shop.stock import AVAILABILITY, CHART, REASON_MAX, STOCK_MAX, size_views

web = APIRouter(include_in_schema=False, route_class=ReleasingRoute)
api = APIRouter(tags=["shop"], route_class=ReleasingRoute)

NUMBER = "number_"  # a field of the form of arrival: number_<id of the size>
DESCRIBED = ("name", "availability", "expected_on")


def _url(item_id: str) -> str:
    return f"/shop/items/{item_id}/stock"


def _svc(db: Any, ctx: Any, perms: Any) -> ShopService:
    perms.require(f"{ITEM}.update")
    return ShopService(db, ctx, perms)


def _page(
    page: Any,
    svc: ShopService,
    item: ShopItem,
    *,
    errors: dict[str, str] | None = None,
    form: str = "",
    typed: dict[str, str] | None = None,
) -> Response:
    """``form``: the one that came back with ``errors``: "receive", "chart" or
    "<what>:<id of the size>"."""
    moves = svc.stock.moves(item)
    who = {m.created_by for m in moves if m.created_by}
    names = {
        uid: name or username
        for uid, name, username in svc.session.execute(
            select(User.id, User.display_name, User.username).where(User.id.in_(who))
        )
    }
    return page.render(  # type: ignore[no-any-return]
        "shop/stock.html",
        status_code=422 if errors else 200,
        item=item,
        sizes=size_views(item, page.today()),
        moves=moves,
        names=names,
        errors=errors or {},
        form=form,
        typed=typed or {},
        availabilities=AVAILABILITY,
        availability_badge=AVAILABILITY_BADGE,
        chart=CHART,
        reason_max=REASON_MAX,
        stock_max=STOCK_MAX,
    )


@web.get("/shop/items/{item_id}/stock")
def stock_page(item_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    svc = _svc(db, ctx, perms)
    return _page(page, svc, svc.item(item_id))


@web.post("/shop/items/{item_id}/stock/count")
def stock_count(item_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    """Begin to count an item that nobody counted."""
    svc = _svc(db, ctx, perms)
    svc.save_item({"count_stock": True}, svc.item(item_id))
    db.commit()
    return redirect(_url(item_id), flash=("success", "shop.flash.counting"))


@web.post("/shop/items/{item_id}/stock/receive")
async def stock_receive(
    item_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = _svc(db, ctx, perms)
    item = svc.item(item_id)
    typed = {k: str(v) for k, v in (await request.form()).items()}
    numbers = {k.removeprefix(NUMBER): v for k, v in typed.items() if k.startswith(NUMBER)}
    try:
        svc.stock.receive(item.id, numbers, typed.get("note"))
    except ValidationFailed as exc:
        db.rollback()
        return _page(page, svc, item, errors=exc.errors, form="receive", typed=typed)
    except NotFound:  # a size that somebody has just taken off the item
        db.rollback()
        gone = {"numbers": "shop.error.receive_gone"}
        return _page(page, svc, item, errors=gone, form="receive", typed=typed)
    db.commit()
    return redirect(_url(item.id), flash=("success", "shop.flash.received"))


@web.post("/shop/items/{item_id}/stock/chart")
async def stock_chart(
    item_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """The whole table of sizes at once."""
    svc = _svc(db, ctx, perms)
    item = svc.item(item_id)
    typed = {k: str(v) for k, v in (await request.form()).items()}
    try:
        for size in list(item.size_rows):
            line = {k: typed[f"{k}_{size.id}"] for k in CHART if f"{k}_{size.id}" in typed}
            if line:
                svc.stock.describe(item.id, size.id, line)
    except ValidationFailed as exc:
        db.rollback()
        return _page(page, svc, item, errors=exc.errors, form="chart", typed=typed)
    db.commit()
    return redirect(_url(item.id), flash=("success", "shop.flash.chart_saved"))


@web.post("/shop/items/{item_id}/stock/sizes/{size_id}")
async def stock_size(
    item_id: str,
    size_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
) -> Response:
    svc = _svc(db, ctx, perms)
    item = svc.item(item_id)
    typed = {k: str(v) for k, v in (await request.form()).items()}
    try:
        svc.stock.describe(item.id, size_id, {k: typed[k] for k in DESCRIBED if k in typed})
    except ValidationFailed as exc:
        db.rollback()
        return _page(page, svc, item, errors=exc.errors, form=f"size:{size_id}", typed=typed)
    db.commit()
    return redirect(_url(item.id), flash=("success", "shop.flash.size_saved"))


@web.post("/shop/items/{item_id}/stock/sizes/{size_id}/correct")
async def stock_correct(
    item_id: str,
    size_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
) -> Response:
    svc = _svc(db, ctx, perms)
    item = svc.item(item_id)
    typed = {k: str(v) for k, v in (await request.form()).items()}
    try:
        svc.stock.correct(
            item.id, size_id, typed.get("number"), typed.get("note"), typed.get("was")
        )
    except ValidationFailed as exc:
        db.rollback()
        return _page(page, svc, item, errors=exc.errors, form=f"correct:{size_id}", typed=typed)
    db.commit()
    return redirect(_url(item.id), flash=("success", "shop.flash.corrected"))


# ---- API ------------------------------------------------------------------------------


class MoveOut(BaseModel):
    size_id: str
    size: str
    kind: str = Field(description="received | corrected | taken | returned | unplaced")
    delta: int
    after: int
    note: str | None
    order_id: str | None
    created_at: datetime


class StockOut(BaseModel):
    item_id: str
    count_stock: bool
    stock: int | None = Field(description="Left in all sizes; null: nobody counts")
    sizes: list[SizeOut]
    moves: list[MoveOut] = Field(description="What changed the numbers, the newest first")


class ReceiveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    numbers: dict[str, int] = Field(description="How many arrived, by the id of the size")
    note: str | None = None


class CorrectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stock: int = Field(description="The number counted")
    reason: str
    was: int | None = Field(
        default=None, description="The number you saw: another one by now is refused"
    )


class SizeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    availability: str | None = Field(
        default=None, description='in_stock | to_order | out; "" or null: as the item says'
    )
    expected_on: date | None = None
    height: str | None = None
    weight: str | None = None
    ounces: str | None = None


def _stock_out(svc: ShopService, item: ShopItem) -> StockOut:
    return StockOut(
        item_id=item.id,
        count_stock=item.count_stock,
        stock=item.stock,
        sizes=[size_out(item, s) for s in item.size_rows],
        moves=[
            MoveOut(
                size_id=m.size_id,
                size=m.size_name,
                kind=m.kind,
                delta=m.delta,
                after=m.after,
                note=m.note,
                order_id=m.order_id,
                created_at=m.created_at,
            )
            for m in svc.stock.moves(item)
        ],
    )


@api.get("/shop/items/{item_id}/stock", response_model=StockOut)
def api_stock(item_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> StockOut:
    """The sizes of an item, how many are left and why the numbers changed."""
    svc = _svc(db, ctx, perms)
    return _stock_out(svc, svc.item(item_id))


@api.post("/shop/items/{item_id}/stock/receive", response_model=StockOut)
def api_receive(
    item_id: str, body: ReceiveIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> StockOut:
    """Goods arrived: the numbers are added to what is left."""
    svc = _svc(db, ctx, perms)
    item = svc.item(item_id)
    svc.stock.receive(item.id, body.numbers, body.note)
    db.commit()
    return _stock_out(svc, item)


@api.put("/shop/items/{item_id}/sizes/{size_id}/stock", response_model=StockOut)
def api_correct(
    item_id: str, size_id: str, body: CorrectIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> StockOut:
    """Correct the number left of a size; the reason is required."""
    svc = _svc(db, ctx, perms)
    item = svc.item(item_id)
    svc.stock.correct(item.id, size_id, body.stock, body.reason, body.was)
    db.commit()
    return _stock_out(svc, item)


@api.patch("/shop/items/{item_id}/sizes/{size_id}", response_model=StockOut)
def api_size(
    item_id: str, size_id: str, body: SizeIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> StockOut:
    """Change the fields that are sent: the name, whether the size is awaited and from
    when, its line in the table of sizes."""
    svc = _svc(db, ctx, perms)
    item = svc.item(item_id)
    svc.stock.describe(item.id, size_id, body.model_dump(exclude_unset=True))
    db.commit()
    return _stock_out(svc, item)
