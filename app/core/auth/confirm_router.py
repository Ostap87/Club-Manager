"""Routes of the sign-in protection: confirming again, the notice about a new device and
the link «Це не я». Mounted by :mod:`app.core.auth.router`.

``confirmation_response`` is the answer to :class:`ConfirmationRequired`
(``app/main.py``): see :mod:`app.core.auth.confirm` for what each kind of request gets.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any
from urllib.parse import quote, urlsplit

from fastapi import BackgroundTasks, Form, HTTPException, Request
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
from app.core.auth.reset import send_letters
from app.core.auth.service import LOCKED, AuthService, ResolvedSession
from app.core.config import Settings
from app.core.db import get_db
from app.core.i18n import get_translator
from app.core.models import KnownDevice
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect

web = APIRouter(include_in_schema=False)
api = APIRouter()

# The token of «Це не я» is in the address: not in a Referer header, not in a cache.
PRIVATE = {"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}
_FORMS = ("application/x-www-form-urlencoded", "multipart/form-data")
_SECRET = re.compile(r"passw|secret|api_?key", re.IGNORECASE)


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
    again: list[str] = []
    files = False
    if request.headers.get("content-type", "").startswith(_FORMS):
        form = await request.form()
        for name, value in form.multi_items():
            if not isinstance(value, str):
                files = files or bool(value.filename)
            elif name in (CSRF_FIELD, CONFIRM_FIELD):
                continue
            elif value and _SECRET.search(name):
                again.append(name)  # never written into the page: typed once more
            else:
                fields.append((name, value))
    with get_db().session() as db:
        page = Page(request, db, settings, getattr(request.state, "auth", None))
        return page.render(
            "core/confirm_again.html",
            status_code=400 if exc.error else 403,
            # A file cannot be put back into a form: confirm first, then fill it in again.
            action=CONFIRM_PATH if files else _here(request),
            secret_name="secret" if files else CONFIRM_FIELD,
            fields=[("next", _back(request))] if files else fields,
            again=[] if files else again,
            files=files,
            error=exc.error,
            error_text=_locked_text(page, exc.error),
            back=_back(request),
        )


def _locked_text(page: Page, error: str | None) -> str | None:
    """The lock after wrong answers says how long it holds, as the sign-in does."""
    if error != LOCKED or page.auth is None:
        return None
    minutes = AuthService(page.db, page.settings).confirm_lock_minutes(page.auth.session)
    return page.t.gettext("auth.login.locked_for", minutes=minutes)


def _here(request: Request) -> str:
    query = f"?{request.url.query}" if request.url.query else ""
    return request.url.path + query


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
        error_text=_locked_text(page, error),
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


def _not_mine_page(
    page: Page, auth: ResolvedSession, device: KnownDevice, errors: list[str]
) -> Response:
    return page.render(
        "core/sign_in_not_mine.html",
        status_code=400 if errors else 200,
        device=device,
        errors=errors,
        keeps_second_step=auth.session.device_id is None,
    )


@web.get("/account/devices/{device_id}/not-mine")
def device_not_mine_page(
    device_id: str, page: PageDep, db: DbSession, auth: Auth, actor: ActorDep
) -> Response:
    """Asks for the new password; nothing has happened yet."""
    try:
        row = devices.asked(db, auth, device_id)
    except LookupError:
        return redirect("/account/password", flash=("info", "auth.device.gone"))
    return _not_mine_page(page, auth, row, [])


@web.post("/account/devices/{device_id}/not-mine")
def device_not_mine(
    device_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    auth: Auth,
    actor: ActorDep,
    tasks: BackgroundTasks,
    current_password: Annotated[str, Form(max_length=1024)] = "",
    new_password: Annotated[str, Form(max_length=1024)] = "",
    confirm_password: Annotated[str, Form(max_length=1024)] = "",
) -> Response:
    try:
        row = devices.asked(db, auth, device_id)
        answer = (
            devices.Answer(("auth.password.mismatch",))
            if new_password != confirm_password
            else devices.not_mine(
                db, settings, auth, device_id, current_password, new_password, client_ip(request)
            )
        )
    except LookupError:
        return redirect("/account/password", flash=("info", "auth.device.gone"))
    if answer.errors:
        return _not_mine_page(page, auth, row, list(answer.errors))
    if answer.letters:
        tasks.add_task(send_letters, answer.letters, settings)
    # The start page shows the notice of the next device that waits; the message says so.
    kept, lost, more = answer.second_step_kept, bool(answer.lost), bool(answer.waiting)
    if kept:  # its text speaks of the other notices already
        key = (
            "auth.device.not_mine_done_kept_chat_lost" if lost else "auth.device.not_mine_done_kept"
        )
    elif lost and more:
        key = "auth.device.not_mine_done_chat_lost_more"
    elif lost:
        key = "auth.device.not_mine_done_chat_lost"
    elif more:
        key = "auth.device.not_mine_done_more"
    else:
        key = "auth.device.not_mine_done"
    level = "warning" if kept or lost or more else "success"
    return redirect("/", flash=(level, key))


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
    tasks: BackgroundTasks,
) -> Response:
    found = devices.find_alarm(db, token)
    if found is None:
        return _alarm_page(page, "gone", 404)
    if auth is not None and auth.user.id != found[1].id:
        return _alarm_page(page, "other", 403)
    answer = devices.raise_alarm(db, settings, token, client_ip(request))
    if answer is None:
        return _alarm_page(page, "gone", 404)
    if answer.letters:
        tasks.add_task(send_letters, answer.letters, settings)
    return _alarm_page(
        page,
        "sent" if answer.sent else "change",
        200,
        lost=bool(answer.lost),
        waiting=answer.waiting,
    )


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


class NotMineIn(BaseModel):
    current_password: str = Field(max_length=1024)
    new_password: str = Field(max_length=1024)


class NotMineOut(BaseModel):
    channels_lost: list[str] = Field(
        description="Channels linked before («telegram») that could not be linked again"
    )
    second_step_kept: bool = Field(
        description="Two-step sign-in or the recovery codes were changed from the device and stay"
    )
    still_waiting: list[DeviceOut] = Field(
        default_factory=list,
        description="The other new devices nobody has answered about: each has its own answer",
    )


@api.post("/devices/{device_id}/not-mine", response_model=NotMineOut, responses={400: {}, 404: {}})
def api_device_not_mine(
    device_id: str,
    body: NotMineIn,
    request: Request,
    db: DbSession,
    settings: SettingsDep,
    auth: Auth,
    actor: ActorDep,
    tasks: BackgroundTasks,
) -> Response | NotMineOut:
    """Ends every other session, puts back what was changed from the device and sets the
    new password, all at once."""
    try:
        answer = devices.not_mine(
            db,
            settings,
            auth,
            device_id,
            body.current_password,
            body.new_password,
            client_ip(request),
        )
    except LookupError as e:
        raise HTTPException(404) from e
    if answer.errors:
        body_out = {"detail": "invalid", "errors": list(answer.errors)}
        return JSONResponse(body_out, status_code=400)
    if answer.letters:
        tasks.add_task(send_letters, answer.letters, settings)
    return NotMineOut(
        channels_lost=list(answer.lost),
        second_step_kept=answer.second_step_kept,
        still_waiting=[
            DeviceOut(id=w.id, device=w.kind, signed_in_at=w.at) for w in answer.waiting
        ],
    )
