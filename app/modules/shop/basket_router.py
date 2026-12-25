"""The basket of the staff ("/shop/basket": several things for one person, asked for or
handed over at once) and the photos of an item besides the main one."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, File, Request, UploadFile
from fastapi.responses import Response
from starlette.datastructures import UploadFile as StarletteUpload

from app.core.auth.deps import ClubCtx, DbSession, Perms, SettingsDep
from app.core.errors import ValidationFailed
from app.core.storage import StorageDep, file_response
from app.core.web.release import ReleasingRoute
from app.core.web.templating import PageDep, redirect
from app.modules.shop.basket import seen_lines, totals, typed_quantities, with_line
from app.modules.shop.gallery import MORE_MAX, Gallery
from app.modules.shop.payment import METHODS
from app.modules.shop.router import ItemOut, _common, _item_out, _orders_access, _svc
from app.modules.shop.service import ITEM, ORDER, QUANTITY_MAX, ShopService

web = APIRouter(include_in_schema=False, route_class=ReleasingRoute)
api = APIRouter(tags=["shop"], route_class=ReleasingRoute)

PAGE = "/shop/basket"
FIELDS = ("athlete_id", "customer", "note", "issued", "paid", "paid_on", "paid_method")


def _page(
    page: Any,
    svc: ShopService,
    values: dict[str, str],
    errors: dict[str, str],
    typed: dict[str, str] | None = None,
) -> Response:
    lines = svc.basket().lines()
    errors = with_line(errors)
    return page.render(  # type: ignore[no-any-return]
        "shop/basket.html",
        status_code=422 if errors else 200,
        lines=lines,
        seen=seen_lines(lines),
        typed=typed or {},
        sums=totals([(x.total, x.item.currency) for x in lines]),
        athletes=svc.athletes() if lines else [],
        can_hand_over=svc.perms.can(f"{ORDER}.update"),
        methods=METHODS,
        today=page.today(),
        quantity_max=QUANTITY_MAX,
        v=values,
        errors=errors,
        **_common(svc),
    )


@web.get("/shop/basket")
def basket_page(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    _orders_access(perms, "create")
    return _page(page, _svc(db, ctx, perms), {}, {})


@web.post("/shop/basket")
async def basket_place(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    _orders_access(perms, "create")
    svc = _svc(db, ctx, perms)
    form = await request.form()
    raw = {k: str(form.get(k) or "") for k in FIELDS}
    # The day and the way stand on the form filled in; without the mark they say nothing.
    sent = raw if raw["paid"] else {**raw, "paid_on": "", "paid_method": ""}
    typed = typed_quantities(form)
    seen = form.get("seen")
    try:
        svc.place(svc.basket().take(typed, None if seen is None else str(seen)), sent)
    except ValidationFailed as exc:
        db.rollback()
        return _page(page, svc, raw, exc.errors, typed)
    db.commit()
    back = "/shop/orders" if perms.can(f"{ORDER}.read") else "/shop"
    done = "shop.flash.handed_over" if raw["issued"] else "shop.flash.ordered"
    return redirect(back, flash=("success", done))


@web.get("/shop/basket/lines")
def basket_lines_again(perms: Perms) -> Response:
    """The address a counted page was left at: opened again it is the basket."""
    _orders_access(perms, "create")
    return redirect(PAGE)


@web.post("/shop/basket/lines")
async def basket_lines(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """Count the sum again with the numbers typed; the rest of the form stays as typed."""
    _orders_access(perms, "create")
    svc = _svc(db, ctx, perms)
    form = await request.form()
    raw = {k: str(form.get(k) or "") for k in FIELDS}
    typed = typed_quantities(form)
    try:
        svc.basket().change(typed)
    except ValidationFailed as exc:
        db.rollback()
        return _page(page, svc, raw, exc.errors, typed)
    db.commit()
    return _page(page, svc, raw, {})


@web.post("/shop/basket/lines/{line_id}/remove")
def basket_line_remove(line_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    _orders_access(perms, "create")
    _svc(db, ctx, perms).basket().remove(line_id)
    db.commit()
    return redirect(PAGE)


# ---- photos ---------------------------------------------------------------------------


def _gallery(db: Any, ctx: Any, perms: Any, storage: Any, settings: Any) -> Gallery:
    perms.require(f"{ITEM}.update")
    return Gallery(db, ctx, storage, settings.max_upload_mb)


def _photos_page(page: Any, svc: ShopService, item_id: str, errors: dict[str, str]) -> Response:
    return page.render(  # type: ignore[no-any-return]
        "shop/photos.html",
        status_code=422 if errors else 200,
        item=svc.item(item_id),
        errors=errors,
        more_max=MORE_MAX,
        **_common(svc),
    )


@web.get("/shop/items/{item_id}/photos")
def photos_page(item_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(f"{ITEM}.update")
    return _photos_page(page, _svc(db, ctx, perms), item_id, {})


@web.post("/shop/items/{item_id}/photos")
async def photos_add(
    item_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    gallery = _gallery(db, ctx, perms, storage, settings)
    svc = _svc(db, ctx, perms)
    item = svc.item(item_id)
    chosen = (await request.form()).getlist("photos")
    files = [await f.read() for f in chosen if isinstance(f, StarletteUpload) and f.filename]
    try:
        gallery.add(item, files)
    except ValidationFailed as exc:
        db.rollback()
        return _photos_page(page, svc, item_id, exc.errors)
    db.commit()
    return redirect(f"/shop/items/{item_id}/photos", flash=("success", "shop.flash.photos_added"))


@web.get("/shop/items/{item_id}/photos/{photo_id}")
def more_photo(
    item_id: str,
    photo_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    size: str = "",
) -> Response:
    perms.require(f"{ITEM}.read")
    photo = Gallery.photo(_svc(db, ctx, perms).visible_item(item_id), photo_id)
    return file_response(storage, photo.photo_thumb_key if size == "thumb" else photo.photo_key)


@web.post("/shop/items/{item_id}/photos/{photo_id}/main")
def photo_main(
    item_id: str,
    photo_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    gallery = _gallery(db, ctx, perms, storage, settings)
    gallery.make_main(_svc(db, ctx, perms).item(item_id), photo_id)
    db.commit()
    return redirect(f"/shop/items/{item_id}/photos", flash=("success", "shop.flash.photo_main"))


@web.post("/shop/items/{item_id}/photos/{photo_id}/remove")
def photo_remove(
    item_id: str,
    photo_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    gallery = _gallery(db, ctx, perms, storage, settings)
    gallery.remove(_svc(db, ctx, perms).item(item_id), photo_id)
    db.commit()
    return redirect(f"/shop/items/{item_id}/photos", flash=("success", "shop.flash.photo_removed"))


@api.post("/shop/items/{item_id}/photos", response_model=ItemOut)
async def api_photo_add(
    item_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
    file: UploadFile = File(...),
) -> ItemOut:
    """One more photo (JPEG, PNG or WebP). An item without any gets it as the main one."""
    gallery = _gallery(db, ctx, perms, storage, settings)
    item = _svc(db, ctx, perms).item(item_id)
    gallery.add(item, [await file.read()])
    db.commit()
    return _item_out(item)


@api.delete("/shop/items/{item_id}/photos/{photo_id}", response_model=ItemOut)
def api_photo_remove(
    item_id: str,
    photo_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> ItemOut:
    gallery = _gallery(db, ctx, perms, storage, settings)
    item = _svc(db, ctx, perms).item(item_id)
    gallery.remove(item, photo_id)
    db.commit()
    return _item_out(item)
