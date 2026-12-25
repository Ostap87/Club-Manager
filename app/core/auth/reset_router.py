"""Routes of the password reset by e-mail and of the account's own e-mail address.

Mounted by :mod:`app.core.auth.router`, so ``app/main.py`` stays as it is.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import BackgroundTasks, Form, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.auth.account_lock import let_go
from app.core.auth.deps import (
    ActorDep,
    Auth,
    DbSession,
    SettingsDep,
    client_ip,
)
from app.core.auth.email import InvalidEmail, normalize_email
from app.core.auth.reset import (
    OutgoingMail,
    PasswordResetService,
    email_letters,
    send_letters,
)
from app.core.auth.service import AuthService
from app.core.auth.sign_in_changes import EMAIL, note
from app.core.config import Settings
from app.core.models import User, UserSession
from app.core.rbac.account_scope import is_protected
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["auth"])

# The token is in the address of the reset page: it must not leave in a Referer header
# and must not be cached.
PRIVATE = {"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}


def _require_available(db: Session, settings: Settings) -> PasswordResetService:
    svc = PasswordResetService(db, settings)
    if not svc.available():
        raise HTTPException(status_code=404)
    return svc


# ---- forgot -----------------------------------------------------------------------------


@web.get("/password/forgot")
def forgot_page(page: PageDep, db: DbSession, settings: SettingsDep) -> Response:
    _require_available(db, settings)
    return page.render("core/password_forgot.html", sent=False)


@web.post("/password/forgot")
def forgot_submit(
    request: Request,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    tasks: BackgroundTasks,
    identifier: Annotated[str, Form(max_length=254)] = "",
) -> Response:
    svc = _require_available(db, settings)
    tasks.add_task(send_letters, svc.request(identifier, client_ip(request)), settings)
    return page.render("core/password_forgot.html", sent=True)


# ---- reset ------------------------------------------------------------------------------


def _reset_page(page: Page, token: str, errors: list[str], *, valid: bool = True) -> Response:
    response = page.render(
        "core/password_reset.html",
        status_code=200 if valid and not errors else 400,
        token=token,
        errors=errors,
        valid=valid,
    )
    response.headers.update(PRIVATE)
    return response


@web.get("/password/reset/{token}")
def reset_page(token: str, page: PageDep, db: DbSession, settings: SettingsDep) -> Response:
    svc = _require_available(db, settings)
    return _reset_page(page, token, [], valid=svc.lookup(token) is not None)


@web.post("/password/reset/{token}")
def reset_submit(
    token: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    tasks: BackgroundTasks,
    new_password: Annotated[str, Form(max_length=1024)] = "",
    confirm_password: Annotated[str, Form(max_length=1024)] = "",
) -> Response:
    svc = _require_available(db, settings)
    errors, messages = svc.complete(token, new_password, confirm_password, client_ip(request))
    if errors:
        return _reset_page(page, token, errors, valid=errors != ["auth.reset.invalid"])
    if messages:
        tasks.add_task(send_letters, messages, settings)
    response = redirect("/login", flash=("success", "auth.reset.done"))
    response.headers.update(PRIVATE)
    return response


# ---- the account's own address -----------------------------------------------------------


def change_email(
    db: Session,
    settings: Settings,
    user: User,
    club_id: str,
    current: str,
    raw: str,
    ip: str,
    session: UserSession | None = None,
) -> tuple[dict[str, str], list[OutgoingMail]]:
    """Set the account's address after checking the current password. Returns field
    errors and, when mail is set up, the letters to the old and the new address."""
    errors, letters, _ended = _change_email(db, settings, user, club_id, current, raw, ip, session)
    return errors, letters


def _change_email(
    db: Session,
    settings: Settings,
    user: User,
    club_id: str,
    current: str,
    raw: str,
    ip: str,
    session: UserSession | None,
) -> tuple[dict[str, str], list[OutgoingMail], int]:
    """:func:`change_email`, and how many other sessions of the account ended: links for a
    new password go to the address, so whoever is signed in elsewhere signs in again
    (``AuthService.end_other_sessions``)."""
    service = AuthService(db, settings)
    if problem := service.ask_password(user, current, ip, session):
        return {"current_password": problem}, [], 0
    try:
        email = normalize_email(raw)
    except InvalidEmail:
        let_go(db)
        return {"email": "auth.email.invalid"}, [], 0
    old = user.email
    if email == old:
        let_go(db)
        return {}, [], 0
    if email is None and is_protected(user):
        # Also a coach with the administrator's powers: the address is the way back.
        let_go(db)
        return {"email": "auth.email.required_admin"}, [], 0
    user.email = email
    note(db, user, EMAIL, old, email)
    service.cancel_resets(user.id)
    ended = service.end_other_sessions(user, session)
    db.commit()
    return {}, email_letters(db, settings, user, old, club_id), ended


@web.post("/account/email")
def email_submit(
    request: Request,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    auth: Auth,
    actor: ActorDep,
    tasks: BackgroundTasks,
    email: Annotated[str, Form(max_length=300)] = "",
    current_password: Annotated[str, Form(max_length=1024)] = "",
) -> Response:
    assert actor.club_id is not None
    errors, letters, ended = _change_email(
        db,
        settings,
        auth.user,
        actor.club_id,
        current_password,
        email,
        client_ip(request),
        auth.session,
    )
    if errors:
        from app.core.auth.router import password_page_response

        return password_page_response(
            page, db, settings, auth, [], email_errors=errors, email_value=email
        )
    if letters:
        tasks.add_task(send_letters, letters, settings)
    saved = "auth.email.saved_sessions_ended" if ended else "auth.email.saved"
    return redirect("/account/password", flash=("success", saved))


# ---- API --------------------------------------------------------------------------------


class ForgotIn(BaseModel):
    identifier: str = Field(min_length=1, max_length=254)


class ResetIn(BaseModel):
    token: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=1, max_length=1024)


class EmailIn(BaseModel):
    email: str = Field(max_length=300)
    current_password: str = Field(max_length=1024)


@api.post("/password/forgot", status_code=202)
def api_forgot(
    body: ForgotIn,
    request: Request,
    db: DbSession,
    settings: SettingsDep,
    tasks: BackgroundTasks,
) -> dict[str, bool]:
    """Always the same answer, whether an account matched or not."""
    svc = _require_available(db, settings)
    tasks.add_task(send_letters, svc.request(body.identifier, client_ip(request)), settings)
    return {"ok": True}


@api.post("/password/reset", status_code=204, responses={400: {}})
def api_reset(
    body: ResetIn,
    request: Request,
    db: DbSession,
    settings: SettingsDep,
    tasks: BackgroundTasks,
) -> Response:
    svc = _require_available(db, settings)
    errors, messages = svc.complete(
        body.token, body.new_password, body.new_password, client_ip(request)
    )
    if errors:
        return JSONResponse({"detail": "invalid", "errors": errors}, status_code=400)
    if messages:
        tasks.add_task(send_letters, messages, settings)
    return Response(status_code=204)


@api.put("/email", responses={400: {}})
def api_email(
    request: Request,
    body: EmailIn,
    db: DbSession,
    settings: SettingsDep,
    auth: Auth,
    actor: ActorDep,
    tasks: BackgroundTasks,
) -> Response:
    assert actor.club_id is not None
    errors, letters, ended = _change_email(
        db,
        settings,
        auth.user,
        actor.club_id,
        body.current_password,
        body.email,
        client_ip(request),
        auth.session,
    )
    if errors:
        return JSONResponse({"detail": "invalid", "errors": errors}, status_code=400)
    if letters:
        tasks.add_task(send_letters, letters, settings)
    # ``sessions_ended``: the other sessions of the account, which sign in again.
    return JSONResponse({"email": auth.user.email, "sessions_ended": ended})
