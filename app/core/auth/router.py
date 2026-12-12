"""Login/logout/password routes for the web UI and the JSON API."""

from __future__ import annotations

from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app.core.auth.deps import (
    SESSION_COOKIE,
    ActorDep,
    Auth,
    DbSession,
    OptionalAuth,
    Perms,
    SettingsDep,
    client_ip,
)
from app.core.auth.schemas import ClubOut, LoginIn, MeOut, PasswordChangeIn
from app.core.auth.service import AuthError, AuthService
from app.core.auth.twofactor_router import AnyAuth, pending_target
from app.core.auth.twofactor_router import api as twofactor_api
from app.core.auth.twofactor_router import web as twofactor_web
from app.core.config import Settings
from app.core.i18n import get_translator
from app.core.models import Club, User
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.permissions import resources
from app.core.ui import hidden_ui
from app.core.web.templating import PageDep, redirect

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/api/v1/auth", tags=["auth"])


def _safe_next(value: str | None) -> str:
    if value and value.startswith("/") and not value.startswith("//") and "\\" not in value:
        return value
    return "/"


def _set_session_cookie(response: Response, token: str, settings: Settings) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        max_age=settings.session_ttl_hours * 3600,
        path="/",
    )


def _login(db: Session, settings: Settings, username: str, password: str, ip: str) -> str:
    svc = AuthService(db, settings)
    user = svc.authenticate(username, password, ip)
    # Phase 1: the first membership is the active club. A club switcher comes with
    # multi-club onboarding (Phase 2); sessions are already club-scoped.
    club_id = user.memberships[0].club_id
    return svc.create_session(user, club_id, ip)


# ---- web --------------------------------------------------------------------------------


def _after_password(next_url: str, db: Session, token: str, settings: Settings) -> str:
    """Where to go after a correct password: the code step, forced setup or ``next``."""
    resolved = AuthService(db, settings).resolve(token)
    target = pending_target(resolved)
    if target == "/login/2fa":
        return f"/login/2fa?next={quote(next_url)}"
    return target or next_url


@web.get("/login")
def login_page(
    page: PageDep, auth: OptionalAuth, any_auth: AnyAuth, next: str | None = None
) -> Response:
    if auth is not None:
        return RedirectResponse(_safe_next(next), status_code=303)
    target = pending_target(any_auth)
    if target == "/login/2fa":
        return RedirectResponse(f"/login/2fa?next={quote(_safe_next(next))}", status_code=303)
    if target is not None:
        return RedirectResponse(target, status_code=303)
    return page.render("core/login.html", next=_safe_next(next), error=None)


@web.post("/login")
def login_submit(
    request: Request,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    username: Annotated[str, Form(max_length=64)] = "",
    password: Annotated[str, Form(max_length=1024)] = "",
    next: Annotated[str, Form()] = "/",
) -> Response:
    try:
        token = _login(db, settings, username, password, client_ip(request))
    except AuthError as e:
        return page.render(
            "core/login.html",
            status_code=400,
            next=_safe_next(next),
            error=e.key,
            username=username,
        )
    response = redirect(_after_password(_safe_next(next), db, token, settings), htmx=page.is_htmx)
    _set_session_cookie(response, token, settings)
    return response


@web.post("/logout")
def logout(request: Request, db: DbSession, settings: SettingsDep, actor: ActorDep) -> Response:
    AuthService(db, settings).logout(request.cookies.get(SESSION_COOKIE))
    response = redirect("/login", flash=("info", "auth.logout.done"))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@web.get("/account/password")
def password_page(page: PageDep, actor: ActorDep) -> Response:
    return page.render("core/password.html", errors=[])


@web.post("/account/password")
def password_submit(
    request: Request,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    auth: Auth,
    actor: ActorDep,
    current_password: Annotated[str, Form(max_length=1024)] = "",
    new_password: Annotated[str, Form(max_length=1024)] = "",
    confirm_password: Annotated[str, Form(max_length=1024)] = "",
) -> Response:
    if new_password != confirm_password:
        errors = ["auth.password.mismatch"]
    else:
        errors = AuthService(db, settings).change_password(
            auth.user, current_password, new_password, keep_session=auth.session.id
        )
    if errors:
        return page.render("core/password.html", status_code=400, errors=errors)
    return redirect("/", flash=("success", "auth.password.changed"))


# ---- api --------------------------------------------------------------------------------


def _me(db: Session, auth: Auth, actor: ActorDep, perms: Perms) -> MeOut:
    assert actor.club_id is not None
    club = db.get(Club, actor.club_id)
    assert club is not None
    access = ModuleAccess(db, actor.club_id)
    return MeOut(
        id=auth.user.id,
        username=auth.user.username,
        display_name=auth.user.display_name,
        role=auth.role.value,
        club=ClubOut(id=club.id, name=club.name),
        must_change_password=auth.user.must_change_password,
        csrf_token=auth.session.csrf_token,
        permissions={r.key: perms.level(r.key).value for r in resources.all()},
        modules=[m.name for m in registry.all() if access.is_enabled(m.name, actor.role)],
        hidden_ui=sorted(hidden_ui(db, actor)),
    )


@api.post("/login", response_model=MeOut, responses={400: {}})
def api_login(request: Request, body: LoginIn, db: DbSession, settings: SettingsDep) -> Response:
    try:
        token = _login(db, settings, body.username, body.password, client_ip(request))
    except AuthError as e:
        t = get_translator(settings.default_locale)
        return JSONResponse({"detail": t.gettext(e.key), "code": e.key}, status_code=400)
    resolved = AuthService(db, settings).resolve(token)
    # two_factor_required: send the code to POST /api/v1/auth/2fa/verify next.
    # two_factor_setup_required: set up 2FA via /api/v1/auth/2fa/setup + /confirm first.
    response = JSONResponse(
        {
            "ok": True,
            "two_factor_required": pending_target(resolved) == "/login/2fa",
            "two_factor_setup_required": pending_target(resolved) == "/account/2fa",
        }
    )
    _set_session_cookie(response, token, settings)
    return response


@api.post("/logout", status_code=204)
def api_logout(request: Request, db: DbSession, settings: SettingsDep, actor: ActorDep) -> Response:
    AuthService(db, settings).logout(request.cookies.get(SESSION_COOKIE))
    response = Response(status_code=204)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@api.get("/me", response_model=MeOut)
def api_me(db: DbSession, auth: Auth, actor: ActorDep, perms: Perms) -> MeOut:
    return _me(db, auth, actor, perms)


@api.post("/password", status_code=204, responses={400: {}})
def api_password(
    body: PasswordChangeIn, db: DbSession, settings: SettingsDep, auth: Auth, actor: ActorDep
) -> Response:
    user: User = auth.user
    errors = AuthService(db, settings).change_password(
        user, body.current_password, body.new_password, keep_session=auth.session.id
    )
    if errors:
        return JSONResponse({"detail": "invalid", "errors": errors}, status_code=400)
    return Response(status_code=204)


# 2FA routes live in their own module; mounting them here keeps main.py unchanged.
web.include_router(twofactor_web)
api.include_router(twofactor_api)
