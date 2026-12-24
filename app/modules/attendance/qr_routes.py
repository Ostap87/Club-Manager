"""QR attendance: the pages and the API.

Three groups of routes, all on the attendance module's routers, so all of them are gone
(404) while the module is switched off for the club:

* the athlete's card and a new code: staff who may read attendance and contacts;
* the entrance devices: administrators of the club;
* the device's own page and its scans (``PUBLIC_ROUTES``): no account at all.

**The public routes.** The core mounts a module's routers behind ``module_guard``, which
asks for a signed-in person; a device has none. ``PUBLIC_ROUTES`` are therefore plain
Starlette routes: FastAPI puts router-level and application-level dependencies on its own
path operations only, so these two answer without a session, and do themselves what the
dependencies would have done for them:

* the secret is the token in the address (256 random bits; only its hash is stored, and
  the access log masks it, see ``install_log_mask``);
* the module switch: ``qr.device_by_token`` finds no device while attendance is off for
  the club, so the answer is 404;
* cross-site requests: a scan is accepted only as ``application/json``, which another
  site cannot send without a preflight that is never granted (the rule the core uses for
  its own sign-in API), so no CSRF token is needed, and there is no session to ride on;
* the page allows the camera for itself only (the core's default header forbids it) and
  asks not to be cached, indexed or named in a referrer.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from datetime import datetime
from typing import Any

from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from markupsafe import Markup
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException
from starlette.routing import Route

from app.core import branding
from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms, SettingsDep, client_ip
from app.core.config import Settings
from app.core.context import ClubContext
from app.core.db import get_db, one_request
from app.core.errors import ValidationFailed
from app.core.i18n import Translator, get_translator
from app.core.models import Club
from app.core.rbac.service import PermissionService
from app.core.tenancy import NotFound
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes.models import Athlete, MemberClub
from app.modules.athletes.service import CONTACTS, AthleteRepository
from app.modules.attendance import qr
from app.modules.attendance.models import AttendanceDevice
from app.modules.attendance.router import api, web
from app.modules.attendance.service import ATTENDANCE

DEVICES_PATH = "/admin/attendance-devices"
DEVICE_PATH = "/attendance/device"
LINK_COOKIE = "scm_device_link"
LINK_COOKIE_SECONDS = 600
SCAN_BODY_MAX = 2048  # bytes: a code is 40 digits
# One scan at a time in this process, so that two scans of it do not queue for the
# database's write lock; across processes ``qr.scan`` takes that lock itself. Only a
# scan of a working device within its rate limit waits for it: an unknown link and a
# scan over the limit are answered before, so a flood of them holds no worker here.
SCAN_LOCK = threading.Lock()

# The device page may use the camera of its own origin (the core's default forbids it).
DEVICE_HEADERS = {
    "Permissions-Policy": "camera=(self), microphone=(), geolocation=()",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
}
TONES = {
    qr.MARKED: "success",
    qr.ALREADY: "info",
    qr.NO_TRAINING: "warning",
    qr.OTHER_CLUB: "error",
    qr.INACTIVE: "error",
    qr.UNKNOWN: "error",
    qr.BY_COACH: "warning",
    qr.CANCELLED: "warning",
    qr.MOVED: "warning",
    qr.RATE_LIMITED: "warning",
}


# ---- the athlete's code: staff ---------------------------------------------------------------


def may_see_codes(perms: PermissionService) -> bool:
    """The card names the athlete, so reading attendance is not enough: contacts too."""
    return perms.can_read(ATTENDANCE) and perms.can_read(CONTACTS)


def may_renew_codes(perms: PermissionService) -> bool:
    return may_see_codes(perms) and perms.can(f"{ATTENDANCE}.update")


def _athlete(db: Session, ctx: ClubContext, perms: PermissionService, athlete_id: str) -> Athlete:
    perms.require(f"{ATTENDANCE}.read")
    perms.require(f"{CONTACTS}.read")
    return AthleteRepository(db, ctx).get(athlete_id)  # 404 outside the coach's clubs


class CodeOut(BaseModel):
    athlete_id: str
    code: str = Field(description="What the QR code of the athlete's card says")
    issued_at: datetime | None


def _code_out(db: Session, ctx: ClubContext, athlete: Athlete) -> CodeOut:
    code = qr.ensure_code(db, ctx.club_id, athlete.id)
    row = qr.code_of(db, ctx.club_id, athlete.id)
    return CodeOut(athlete_id=athlete.id, code=code, issued_at=row.issued_at if row else None)


@web.get("/attendance/codes/{athlete_id}")
def code_card(
    athlete_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """The printable card: the name, the club's mark, the QR code."""
    athlete = _athlete(db, ctx, perms, athlete_id)
    code = qr.ensure_code(db, ctx.club_id, athlete.id)
    return page.render(
        "attendance/code_card.html",
        athlete=athlete,
        svg=Markup(qr.qr_svg(code)),  # noqa: S704 - drawn by segno from digits
        can_renew=may_renew_codes(perms),
    )


@web.post("/attendance/codes/{athlete_id}/renew")
def code_renew(athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    athlete = _athlete(db, ctx, perms, athlete_id)
    perms.require(f"{ATTENDANCE}.update")
    qr.renew_code(db, ctx.club_id, athlete.id)
    db.commit()
    return redirect(
        f"/attendance/codes/{athlete.id}", flash=("success", "attendance.code.flash.renewed")
    )


@api.get("/codes/{athlete_id}", response_model=CodeOut)
def api_code(athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> CodeOut:
    """The athlete's attendance code (made the first time it is asked for). Needs the
    right to read attendance and contacts."""
    return _code_out(db, ctx, _athlete(db, ctx, perms, athlete_id))


@api.post("/codes/{athlete_id}/renew", response_model=CodeOut)
def api_code_renew(athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> CodeOut:
    """Replace the code: the old one stops working at once. Needs the write right on
    attendance."""
    athlete = _athlete(db, ctx, perms, athlete_id)
    perms.require(f"{ATTENDANCE}.update")
    qr.renew_code(db, ctx.club_id, athlete.id)
    db.commit()
    return _code_out(db, ctx, athlete)


# ---- entrance devices: administrators -------------------------------------------------------


def device_url(request: Request, settings: Settings, token: str) -> str:
    base = (settings.public_url or str(request.base_url)).rstrip("/")
    return f"{base}{DEVICE_PATH}/{token}"


class DeviceIn(BaseModel):
    name: str = Field(max_length=200)
    member_club_id: str = Field(max_length=26)


class DevicePatch(BaseModel):
    is_active: bool


class DeviceOut(BaseModel):
    id: str
    name: str
    member_club_id: str
    is_active: bool
    last_used_at: datetime | None
    # The address of the scan page: given once, when the device or a new link is made.
    url: str | None = None


def _device_out(d: AttendanceDevice, url: str | None = None) -> DeviceOut:
    return DeviceOut(
        id=d.id,
        name=d.name,
        member_club_id=d.member_club_id,
        is_active=d.is_active,
        last_used_at=d.last_used_at,
        url=url,
    )


@api.get("/devices", response_model=list[DeviceOut])
def api_devices(_admin: AdminActor, db: DbSession, ctx: ClubCtx) -> list[DeviceOut]:
    return [_device_out(d) for d in qr.DeviceService(db, ctx).list()]


@api.post("/devices", response_model=DeviceOut, status_code=201)
def api_device_create(
    body: DeviceIn,
    request: Request,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
) -> DeviceOut:
    """A new entrance device of one member club. ``url`` opens its scan page without
    signing in and is given only in this answer."""
    device, token = qr.DeviceService(db, ctx).create(body.name, body.member_club_id)
    db.commit()
    return _device_out(device, device_url(request, settings, token))


@api.patch("/devices/{device_id}", response_model=DeviceOut)
def api_device_update(
    device_id: str, body: DevicePatch, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> DeviceOut:
    """Switch a device off (its link stops working at once) or on again."""
    svc = qr.DeviceService(db, ctx)
    device = svc.get(device_id)
    svc.set_active(device, body.is_active)
    db.commit()
    return _device_out(device)


@api.post("/devices/{device_id}/link", response_model=DeviceOut)
def api_device_link(
    device_id: str,
    request: Request,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
) -> DeviceOut:
    """A new link for the device; the old one stops working at once."""
    svc = qr.DeviceService(db, ctx)
    device = svc.get(device_id)
    token = svc.new_link(device)
    db.commit()
    return _device_out(device, device_url(request, settings, token))


@api.delete("/devices/{device_id}", status_code=204)
def api_device_delete(device_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx) -> Response:
    svc = qr.DeviceService(db, ctx)
    svc.delete(svc.get(device_id))
    db.commit()
    return Response(status_code=204)


def _stash_link(response: Response, settings: Settings, device_id: str, token: str) -> Response:
    """Hand the new link to the next view of the devices page. The token is known only
    now and must not travel in an address: a short-lived HttpOnly cookie carries it over
    the redirect (as the core does for an invitation link)."""
    response.set_cookie(
        LINK_COOKIE,
        f"{device_id}.{token}",
        max_age=LINK_COOKIE_SECONDS,
        path=DEVICES_PATH,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="strict",
    )
    return response


def _stashed_link(
    request: Request, settings: Settings, svc: qr.DeviceService
) -> dict[str, Any] | None:
    device_id, _, token = (request.cookies.get(LINK_COOKIE) or "").partition(".")
    if not device_id or not token:
        return None
    try:
        device = svc.get(device_id)
    except NotFound:
        return None
    if device.token_hash != qr.hash_token(token):
        return None
    return {"device": device, "url": device_url(request, settings, token)}


def _devices_page(
    page: Page,
    request: Request,
    svc: qr.DeviceService,
    errors: dict[str, str] | None = None,
    values: dict[str, str] | None = None,
    status: int = 200,
) -> Response:
    return page.render(
        "attendance/devices.html",
        status_code=status,
        devices=svc.list(),
        clubs=list(svc.clubs()),
        new_link=_stashed_link(request, page.settings, svc),
        errors=errors or {},
        v=values or {},
        tab="attendance_devices",
    )


@web.get(DEVICES_PATH)
def devices_page(
    request: Request, page: PageDep, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> Response:
    return _devices_page(page, request, qr.DeviceService(db, ctx))


@web.post(DEVICES_PATH)
async def device_create(
    request: Request, page: PageDep, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> Response:
    svc = qr.DeviceService(db, ctx)
    form = await request.form()
    values = {k: str(form.get(k) or "") for k in ("name", "member_club_id")}
    try:
        device, token = svc.create(values["name"], values["member_club_id"])
    except ValidationFailed as exc:
        db.rollback()
        return _devices_page(page, request, svc, exc.errors, values, 422)
    db.commit()
    response = redirect(DEVICES_PATH, flash=("success", "attendance.devices.flash.created"))
    return _stash_link(response, page.settings, device.id, token)


@web.post(DEVICES_PATH + "/{device_id}/toggle")
def device_toggle(device_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx) -> Response:
    svc = qr.DeviceService(db, ctx)
    device = svc.get(device_id)
    svc.set_active(device, not device.is_active)
    db.commit()
    key = "attendance.devices.flash.on" if device.is_active else "attendance.devices.flash.off"
    return redirect(DEVICES_PATH, flash=("success", key))


@web.post(DEVICES_PATH + "/{device_id}/link")
def device_link(
    device_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = qr.DeviceService(db, ctx)
    device = svc.get(device_id)
    token = svc.new_link(device)
    db.commit()
    response = redirect(DEVICES_PATH, flash=("success", "attendance.devices.flash.new_link"))
    return _stash_link(response, settings, device.id, token)


@web.post(DEVICES_PATH + "/{device_id}/delete")
def device_delete(device_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx) -> Response:
    svc = qr.DeviceService(db, ctx)
    svc.delete(svc.get(device_id))
    db.commit()
    return redirect(DEVICES_PATH, flash=("success", "attendance.devices.flash.deleted"))


# ---- the device itself: no account ---------------------------------------------------------


# The person who scans is told about the visitor, not as the visitor.
STAFF_WORDS = frozenset(
    {qr.NO_TRAINING, qr.OTHER_CLUB, qr.INACTIVE, qr.UNKNOWN, qr.BY_COACH, qr.CANCELLED}
)


def answer(t: Translator, outcome: qr.ScanOutcome, *, staff: bool = False) -> dict[str, Any]:
    """What the device shows after a scan: a tone, the name (when there is one to show),
    one message, the training, and the neutral "see the coach". Nothing else about
    anybody leaves the server. ``staff``: the words for a person who scans."""
    if outcome.result == qr.ALREADY and outcome.marked_at:
        message = t.gettext("attendance.scan.already_at", time=outcome.marked_at)
    elif outcome.moved_to is not None:
        day, start = outcome.moved_to
        message = t.gettext("attendance.scan.moved", date=day.strftime("%d.%m.%Y"), time=start)
    else:
        words = "scanner" if staff and outcome.result in STAFF_WORDS else "scan"
        message = t.gettext(f"attendance.{words}.{outcome.result}")
    training = " · ".join(p for p in (outcome.training, outcome.start) if p)
    return {
        "result": outcome.result,
        "tone": TONES.get(outcome.result, "error"),
        "name": outcome.name,
        "message": message,
        "training": training,
        "notice": t.gettext(f"attendance.{'scanner' if staff else 'scan'}.notice")
        if outcome.notice
        else "",
    }


def _device_page(request: Request) -> Response:
    settings: Settings = request.app.state.settings
    db = get_db().session()
    try:
        device = qr.device_by_token(db, str(request.path_params.get("token") or ""))
        if device is None:
            raise HTTPException(status_code=404)
        member_club = db.get(MemberClub, device.member_club_id)
        club = db.get(Club, device.club_id)
        name = club.name.strip() if club is not None else ""
        return Page(request, db, settings, None).render(
            "attendance/device.html",
            headers=dict(DEVICE_HEADERS),
            device=device,
            member_club_label=member_club.label if member_club is not None else "",
            # The standard mark of the device's own club: an uploaded logo is served to
            # signed-in people only.
            brand=branding.Brand(
                name=name, letters=branding.letters(name), color=branding.color(name)
            )
            if name
            else None,
            scan_url=f"{request.url.path.rstrip('/')}/scan",
        )
    finally:
        db.close()


def _device_scan(request: Request, code: object) -> Response:
    settings: Settings = request.app.state.settings
    t = get_translator(settings.default_locale)
    token = str(request.path_params.get("token") or "")
    db = one_request(get_db().session())
    try:
        device = qr.device_by_token(db, token)
        if device is None:
            return JSONResponse({"detail": "not_found"}, status_code=404)
        if not qr.limiter.allow(device.id):
            db.rollback()
            return JSONResponse(
                answer(t, qr.ScanOutcome(qr.RATE_LIMITED)),
                status_code=429,
                headers={"Retry-After": str(int(qr.RATE_WINDOW))},
            )
        ip = client_ip(request)
        with SCAN_LOCK:
            # The device may have been switched off while this scan waited for the lock.
            db.rollback()
            device = qr.device_by_token(db, token)
            if device is None:
                return JSONResponse({"detail": "not_found"}, status_code=404)
            try:
                outcome = qr.scan(db, device, code, ip=ip)
                db.commit()
            except IntegrityError:
                # The coach saved the same athlete's mark on the same sheet at the same
                # moment (one mark per athlete and session): nothing is lost, the next
                # scan of the card finds it. The audit log keeps the attempt.
                db.rollback()
                qr.record_conflict(db, device, ip=ip)
                db.commit()
                return JSONResponse({"detail": "conflict"}, status_code=409)
        return JSONResponse(answer(t, outcome))
    finally:
        db.close()


async def device_page(request: Request) -> Response:
    return await run_in_threadpool(_device_page, request)


async def device_scan(request: Request) -> Response:
    if not request.headers.get("content-type", "").startswith("application/json"):
        return JSONResponse({"detail": "json_required"}, status_code=415)
    raw = await request.body()
    if len(raw) > SCAN_BODY_MAX:
        return JSONResponse({"detail": "too_large"}, status_code=413)
    try:
        body = json.loads(raw)
    except ValueError:
        return JSONResponse({"detail": "bad_request"}, status_code=400)
    code = body.get("code") if isinstance(body, dict) else None
    return await run_in_threadpool(_device_scan, request, code)


PUBLIC_ROUTES = [
    Route(DEVICE_PATH + "/{token}", device_page, methods=["GET"], include_in_schema=False),
    Route(DEVICE_PATH + "/{token}/scan", device_scan, methods=["POST"], include_in_schema=False),
]
web.routes.extend(PUBLIC_ROUTES)


# ---- the token stays out of the access log -------------------------------------------------

_TOKEN_IN_PATH = re.compile(rf"({DEVICE_PATH}/)[^/?#\s\"]+")


class MaskDeviceToken(logging.Filter):
    """``GET /attendance/device/<token>`` in the access log becomes ``.../device/***``:
    the link works for as long as the device does, and logs are read by more people
    than set up devices."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                _TOKEN_IN_PATH.sub(r"\1***", a) if isinstance(a, str) else a for a in record.args
            )
        if isinstance(record.msg, str):
            record.msg = _TOKEN_IN_PATH.sub(r"\1***", record.msg)
        return True


def install_log_mask() -> None:
    logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, MaskDeviceToken) for f in logger.filters):
        logger.addFilter(MaskDeviceToken())
