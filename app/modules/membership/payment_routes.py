"""The payment details of the club: the settings page and its JSON API. Administrators have
it among the settings, the others who were given the right (``DETAILS``) at an address of
their own, as the settings are closed to them. The service checks the right. The cabinet shows
them through its own page and API (:mod:`app.modules.membership.portal`)."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import Response

from app.core.auth.confirm import Confirmed
from app.core.auth.deps import ClubCtx, DbSession, SettingsDep
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.i18n import get_translator
from app.core.web.release import ReleasingRoute
from app.core.web.templating import Page, PageDep, redirect
from app.modules.membership.payment_details import (
    FIELDS,
    LIMITS,
    DetailsRow,
    PaymentDetailsService,
    grouped,
    shown_purpose,
)
from app.modules.membership.schemas import PaymentDetailsIn, PaymentDetailsOut

web = APIRouter(include_in_schema=False, route_class=ReleasingRoute)
api = APIRouter(
    prefix="/membership/payment-details", tags=["membership"], route_class=ReleasingRoute
)

PAGE = "/admin/payment-details"
STAFF_PAGE = "/membership/payment-details"
TAB = "payment_details"


def _address(ctx: ClubContext) -> str:
    return PAGE if ctx.actor.is_admin else STAFF_PAGE


def _page(
    page: Page,
    svc: PaymentDetailsService,
    club: str,
    values: dict[str, Any] | None = None,
    errors: dict[str, str] | None = None,
    version: str | None = None,
    changed: bool = False,
) -> Response:
    rows = svc.rows()
    admin = svc.ctx.actor.is_admin
    if not club and rows and rows[0].club:  # the club's own set is not theirs
        row = rows[0]
    elif not rows:
        return page.render("membership/payment_details_staff.html", rows=rows, row=None)
    else:
        row = svc.row(club or None)
    if values is None:
        values = {f: getattr(row.details, f, None) or "" for f in FIELDS}
        values["iban"] = grouped(values["iban"])
        values["card_number"] = grouped(values["card_number"])
        values["purpose"] = shown_purpose(values["purpose"], page.t)
    return page.render(
        "membership/payment_details.html" if admin else "membership/payment_details_staff.html",
        status_code=409 if changed else 422 if errors else 200,
        rows=rows,
        row=row,
        common=svc.common_filled(),
        sets=len(rows) > (2 if admin else 1) or (admin and row.club is not None),
        v=values,
        errors=errors or {},
        limits=LIMITS,
        version=row.version if version is None else version,
        changed=changed,
        default_purpose=shown_purpose(page.t.gettext("membership.pay.purpose_default"), page.t),
        page_url=_address(svc.ctx),
        tab=TAB,
    )


@web.get(PAGE)
@web.get(STAFF_PAGE)
def settings_page(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    club: str = "",
    id: str = "",
) -> Response:
    svc = PaymentDetailsService(db, ctx)
    address = _address(ctx)
    if id:  # from the change log, which knows the set and not whose it is
        row = svc.by_id(id)
        club = row.club.id if row and row.club else ""
    if id or page.request.url.path != address:
        return redirect(f"{address}?{urlencode({'club': club})}" if club else address)
    return _page(page, svc, club)


@web.post(PAGE)
@web.post(STAFF_PAGE)
async def settings_save(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    _confirmed: Confirmed,
    club: str = "",
) -> Response:
    form = await request.form()
    values = {f: str(form.get(f) or "") for f in FIELDS}
    version = str(form.get("version") or "")
    svc = PaymentDetailsService(db, ctx)
    try:
        svc.save(club or None, svc.clean(values, page.t), version)
    except ValidationFailed as exc:
        db.rollback()
        if "version" in exc.errors:  # show what is there now, not what was typed over it
            return _page(page, svc, club, changed=True)
        return _page(page, svc, club, values, exc.errors, version)
    db.commit()
    return redirect(
        f"{_address(ctx)}?club={club}" if club else _address(ctx),
        flash=("success", "membership.flash.pay_saved"),
    )


# ---- JSON API -------------------------------------------------------------------------------


def _out(row: DetailsRow) -> PaymentDetailsOut:
    return PaymentDetailsOut(
        member_club_id=row.club.id if row.club else None,
        member_club_name=row.club.name if row.club else None,
        filled=row.filled,
        version=row.version,
        **{f: getattr(row.details, f, None) for f in FIELDS},
    )


@api.get("", response_model=list[PaymentDetailsOut])
def api_list(db: DbSession, ctx: ClubCtx) -> list[PaymentDetailsOut]:
    """The sets the caller may change. For an administrator the club's comes first
    (``member_club_id`` is null), then every member club; for others who have the right, the
    member clubs they work in. A set that is not ``filled`` is replaced by the club's."""
    return [_out(r) for r in PaymentDetailsService(db, ctx).rows()]


@api.put("", response_model=PaymentDetailsOut)
def api_save(
    body: PaymentDetailsIn,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    _confirmed: Confirmed,
) -> PaymentDetailsOut:
    """Replaces the whole set: a field left out is emptied. With ``version`` (from the last
    reading) a set changed since then is refused instead of being overwritten."""
    svc = PaymentDetailsService(db, ctx)
    values = svc.clean(
        body.model_dump(exclude={"member_club_id", "version"}),
        get_translator(settings.default_locale),
    )
    svc.save(body.member_club_id, values, body.version)
    db.commit()
    return _out(svc.row(body.member_club_id))
