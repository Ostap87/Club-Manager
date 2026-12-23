"""Routes of the sign-in protection: confirming again, the notice about a new device and
the link «Це не я». Mounted by :mod:`app.core.auth.router`.

``confirmation_response`` is the answer to :class:`ConfirmationRequired`
(``app/main.py``): see :mod:`app.core.auth.confirm` for what each kind of request gets.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from app.core.auth import devices
from app.core.auth.confirm import (
    CONFIRM_API,
    CONFIRM_FIELD,
    CONFIRM_HEADER,
    CONFIRM_MINUTES,
    CONFIRM_PATH,
    ConfirmationRequired,
    confirm,
    confirmed_until,
)
from app.core.auth.deps import (
    CSRF_FIELD,
    ActorDep,
    Auth,
    DbSession,
    OptionalAuth,
    SettingsDep,
    client_ip,
    safe_next,
)
from app.core.config import Settings
from app.core.db import get_db
from app.core.i18n import get_translator
from app.core.web.templating import Page, PageDep, redirect

web = APIRouter(include_in_schema=False)
api = APIRouter()

# The token of «Це не я» is in the address: not in a Referer header, not in a cache.
PRIVATE = {"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}
_FORMS = ("application/x-www-form-urlencoded", "multipart/form-data")


# ---- the refusal -----------------------------------------------------------------------------


async def confirmation_response(
    request: Request, settings: Settings, exc: ConfirmationRequired
) -> Response:
    if request.url.path.startswith("/api/"):
        t = get_translator(settings.default_locale)
        body = {
            "detail": "confirmation_required",
            "message": t.gettext("auth.confirm.api", minutes=CONFIRM_MINUTES),
            "confirm_url": CONFIRM_API,
            "minutes": CONFIRM_MINUTES,
        }
        return JSONResponse(body, status_code=403)
    if request.headers.get("HX-Request") == "true":
        return Response(status_code=403, headers={CONFIRM_HEADER: "1"})
    if request.method in ("GET", "HEAD"):
        query = f"?{request.url.query}" if request.url.query else ""
        return RedirectResponse(
            f"{CONFIRM_PATH}?next={quote(request.url.path + query, safe='')}", status_code=303
        )
    fields: list[tuple[str, str]] = []
    if request.headers.get("content-type", "").startswith(_FORMS):
        form = await request.form()
        fields = [
            (name, value)
            for name, value in form.multi_items()
            if isinstance(value, str) and name not in (CSRF_FIELD, CONFIRM_FIELD)
        ]
    with get_db().session() as db:
        page = Page(request, db, settings, getattr(request.state, "auth", None))
        return page.render(
            "core/confirm_again.html",
            status_code=400 if exc.error else 403,
            action=request.url.path,
            secret_name=CONFIRM_FIELD,
            fields=fields,
            error=exc.error,
            back=_back(request),
        )


def _back(request: Request) -> str:
    """The page the person came from, when it is one of ours."""
    sent = urlsplit(request.headers.get("referer", ""))
    if sent.netloc != request.url.netloc or not sent.path:
        return "/"
    return safe_next(sent.path + (f"?{sent.query}" if sent.query else ""))


# ---- web: confirming ---------------------------------------------------------------------------


@web.get(CONFIRM_PATH)
def confirm_page(page: PageDep, auth: Auth, actor: ActorDep, next: str = "/") -> Response:
    """For an address that was opened (a file to download): asks, then goes on there."""
    if confirmed_until(auth.session) is not None:
        return RedirectResponse(safe_next(next), status_code=303)
    return _confirm_page(page, safe_next(next))


def _confirm_page(page: Page, next_url: str, error: str | None = None) -> Response:
    return page.render(
        "core/confirm_again.html",
        status_code=400 if error else 200,
        action=CONFIRM_PATH,
        secret_name="secret",  # noqa: S106 - the name of the field
        fields=[("next", next_url)],
        error=error,
        back=_back(page.request),
    )


@web.post(CONFIRM_PATH)
def confirm_submit(
    request: Request,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    auth: Auth,
    actor: ActorDep,
    secret: Annotated[str, Form(max_length=1024)] = "",
    next: Annotated[str, Form(max_length=4000)] = "/",
) -> Response:
    error = confirm(db, settings, auth, secret, client_ip(request))
    if error is not None:
        return _confirm_page(page, safe_next(next), error)
    return redirect(safe_next(next))


# ---- web: the notice about a new device ----------------------------------------------------------


@web.post("/account/devices/{device_id}/mine")
def device_mine(
    device_id: str, page: PageDep, db: DbSession, auth: Auth, actor: ActorDep
) -> Response:
    try:
        devices.mine(db, auth, device_id)
    except LookupError:
        return redirect(_back(page.request), flash=("info", "auth.device.gone"))
    return redirect(_back(page.request), flash=("success", "auth.device.mine_done"))


@web.post("/account/devices/{device_id}/not-mine")
def device_not_mine(
    device_id: str, db: DbSession, settings: SettingsDep, auth: Auth, actor: ActorDep
) -> Response:
    try:
        devices.not_mine(db, settings, auth, device_id)
    except LookupError:
        db.rollback()
        return redirect("/account/password", flash=("info", "auth.device.gone"))
    return redirect("/account/password", flash=("warning", "auth.device.not_mine_done"))


# ---- web: the link «Це не я» ---------------------------------------------------------------------


def _alarm_page(page: Page, state: str, status: int, **ctx: Any) -> Response:
    response = page.render("core/sign_in_alarm.html", status_code=status, state=state, **ctx)
    response.headers.update(PRIVATE)
    return response


@web.get(devices.ALARM_PATH + "{token}")
def alarm_page(token: str, page: PageDep, db: DbSession, auth: OptionalAuth) -> Response:
    """Only shows what the button will do; opening the link changes nothing (mail
    programs open links by themselves)."""
    found = devices.find_alarm(db, token)
    if found is None:
        return _alarm_page(page, "gone", 404)
    device, user = found
    if auth is not None and auth.user.id != user.id:
        return _alarm_page(page, "other", 403)
    return _alarm_page(page, "ask", 200, token=token, device=device)


@web.post(devices.ALARM_PATH + "{token}")
def alarm_submit(
    token: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    auth: OptionalAuth,
) -> Response:
    found = devices.find_alarm(db, token)
    if found is None:
        return _alarm_page(page, "gone", 404)
    if auth is not None and auth.user.id != found[1].id:
        return _alarm_page(page, "other", 403)
    sent = devices.raise_alarm(db, settings, token, client_ip(request))
    if sent is None:
        return _alarm_page(page, "gone", 404)
    return _alarm_page(page, "sent" if sent else "change", 200)


# ---- API ----------------------------------------------------------------------------------------


class ConfirmIn(BaseModel):
    secret: str = Field(
        min_length=1,
        max_length=1024,
        description="The password, a code of the authenticator app or a recovery code",
    )


class ConfirmOut(BaseModel):
    confirmed: bool
    until: datetime | None = Field(default=None, description="Until when nothing is asked")


@api.get("/confirm", response_model=ConfirmOut)
def api_confirm_state(auth: Auth, actor: ActorDep) -> ConfirmOut:
    until = confirmed_until(auth.session)
    return ConfirmOut(confirmed=until is not None, until=until)


@api.post("/confirm", response_model=ConfirmOut, responses={400: {}})
def api_confirm(
    body: ConfirmIn,
    request: Request,
    db: DbSession,
    settings: SettingsDep,
    auth: Auth,
    actor: ActorDep,
) -> Response | ConfirmOut:
    """Confirm once more who is asking. Requests that answer 403
    ``confirmation_required`` pass for some minutes after this and after signing in."""
    error = confirm(db, settings, auth, body.secret, client_ip(request))
    if error is not None:
        text = get_translator(settings.default_locale).gettext(error)
        return JSONResponse({"detail": text, "code": error}, status_code=400)
    until = confirmed_until(auth.session)
    return ConfirmOut(confirmed=until is not None, until=until)


class DeviceOut(BaseModel):
    id: str
    device: str
    signed_in_at: datetime


@api.get("/devices/new", response_model=list[DeviceOut])
def api_new_devices(db: DbSession, auth: Auth, actor: ActorDep) -> list[DeviceOut]:
    """Sign-ins from new devices this session may answer about."""
    rows = devices.notices(db, auth.user.id, auth.session)
    return [DeviceOut(id=r.id, device=r.kind, signed_in_at=r.created_at) for r in rows]


@api.post("/devices/{device_id}/mine", status_code=204, responses={404: {}})
def api_device_mine(device_id: str, db: DbSession, auth: Auth, actor: ActorDep) -> Response:
    try:
        devices.mine(db, auth, device_id)
    except LookupError as e:
        raise HTTPException(404) from e
    return Response(status_code=204)


@api.post("/devices/{device_id}/not-mine", status_code=204, responses={404: {}})
def api_device_not_mine(
    device_id: str, db: DbSession, settings: SettingsDep, auth: Auth, actor: ActorDep
) -> Response:
    """Ends every other session; the account must set a new password next."""
    try:
        devices.not_mine(db, settings, auth, device_id)
    except LookupError as e:
        db.rollback()
        raise HTTPException(404) from e
    return Response(status_code=204)
