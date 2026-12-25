"""Login/logout/password routes for the web UI and the JSON API."""

from __future__ import annotations

from typing import Annotated
from urllib.parse import quote

from fastapi import Form, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from app.core.auth import device_pass
from app.core.auth.confirm_router import api as protection_api
from app.core.auth.confirm_router import web as protection_web
from app.core.auth.deps import (
    SESSION_COOKIE,
    ActorDep,
    Auth,
    DbSession,
    OptionalAuth,
    Perms,
    SettingsDep,
    client_ip,
    safe_next,
    set_session_cookie,
)
from app.core.auth.devices import DEVICE_COOKIE, admit, signed_in
from app.core.auth.reset import PasswordResetService, send_letters
from app.core.auth.reset_router import api as reset_api
from app.core.auth.reset_router import web as reset_web
from app.core.auth.schemas import ClubOut, LoginIn, MeOut, PasswordChangeIn, SessionOut
from app.core.auth.service import AuthError, AuthService, ResolvedSession, describe_user_agent
from app.core.auth.twofactor_router import AnyAuth, pending_target
from app.core.auth.twofactor_router import api as twofactor_api
from app.core.auth.twofactor_router import web as twofactor_web
from app.core.config import Settings
from app.core.i18n import get_translator
from app.core.models import Club, User, UserSession
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.permissions import resources
from app.core.ui import hidden_ui
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/api/v1/auth", tags=["auth"])
# The access log never shows the token of a link that lets a new browser in.
device_pass.install_log_mask()


def _login(db: Session, settings: Settings, username: str, password: str, request: Request) -> str:
    svc = AuthService(db, settings)
    ip = client_ip(request)
    user, device = svc.authenticate(username, password, ip, request.cookies.get(DEVICE_COOKIE))
    # The first membership is the active club. Only the super-administrator moves the
    # session to another club afterwards (app/core/auth/club_switch.py).
    club_id = user.memberships[0].club_id
    if not svc.second_step_required(user, club_id):
        # Whoever passes the second step is the person: the day's limit of new devices
        # is for an account that the password alone opens.
        admit(request, db, settings, user)
    agent = request.headers.get("user-agent", "")
    return svc.create_session(user, club_id, ip, user_agent=agent, device=device)


def _refused(response: Response, error: AuthError, settings: Settings) -> Response:
    """The answer to a refused sign-in, with what is to be sent after it. A browser over
    the day's limit of new devices gets the cookie it may ask for a link with."""
    if error.letters:
        response.background = BackgroundTask(send_letters, error.letters, settings)
    if isinstance(error.new_device, str):
        response.set_cookie(
            device_pass.PASS_COOKIE,
            error.new_device,
            httponly=True,
            secure=settings.secure_cookies,
            samesite="lax",
            max_age=device_pass.LINK_MINUTES * 60,
            path="/",
        )
    return response


def _offer(error: AuthError) -> str | None:
    """What the page of a refused sign-in offers about a new browser over the limit."""
    if error.new_device is False:
        return None
    return "link" if error.new_device else "ask_admin"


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
        return RedirectResponse(safe_next(next), status_code=303)
    target = pending_target(any_auth)
    if target == "/login/2fa":
        return RedirectResponse(f"/login/2fa?next={quote(safe_next(next))}", status_code=303)
    if target is not None:
        return RedirectResponse(target, status_code=303)
    return page.render(
        "core/login.html",
        next=safe_next(next),
        error=None,
        reset_available=PasswordResetService(page.db, page.settings).available(),
    )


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
        token = _login(db, settings, username, password, request)
    except AuthError as e:
        refusal = page.render(
            "core/login.html",
            status_code=400,
            next=safe_next(next),
            error=e.key,
            error_text=e.text(page.t.gettext),
            username=username,
            new_device=_offer(e),
            reset_available=PasswordResetService(db, settings).available(),
        )
        return _refused(refusal, e, settings)
    response = redirect(_after_password(safe_next(next), db, token, settings), htmx=page.is_htmx)
    set_session_cookie(response, token, settings)
    signed_in(request, response, db, settings, token)
    return response


# ---- a new browser over the day's limit of new devices (app/core/auth/device_pass.py) ----------

# The token is in the address: not in a Referer header, not in a cache.
_PRIVATE = {"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}


@web.post("/login/new-device")
def new_device_send(
    request: Request, page: PageDep, db: DbSession, settings: SettingsDep
) -> Response:
    """The refused browser asks for the letter with the link."""
    cookie = request.cookies.get(device_pass.PASS_COOKIE)
    sent = device_pass.send(db, settings, cookie, client_ip(request))
    if sent is None:
        return page.render("core/new_device.html", status_code=404, state="gone")
    response = page.render(
        "core/new_device.html", state=sent.state, minutes=device_pass.LINK_MINUTES
    )
    if sent.letters:
        response.background = BackgroundTask(send_letters, list(sent.letters), settings)
    return response


@web.get(device_pass.LINK_PATH + "{token}")
def new_device_page(token: str, page: PageDep, db: DbSession) -> Response:
    """The link of the letter: shows what it is about. Only the button acts."""
    row = device_pass.find(db, token)
    if row is None:
        return page.render("core/new_device.html", status_code=404, state="gone", headers=_PRIVATE)
    return page.render(
        "core/new_device.html", state="ask", token=token, device=row, headers=_PRIVATE
    )


@web.post(device_pass.LINK_PATH + "{token}")
def new_device_allow(token: str, request: Request, page: PageDep, db: DbSession) -> Response:
    if not device_pass.allow(db, token, client_ip(request)):
        return page.render("core/new_device.html", status_code=404, state="gone", headers=_PRIVATE)
    return page.render("core/new_device.html", state="allowed", headers=_PRIVATE)


@web.post("/logout")
def logout(request: Request, db: DbSession, settings: SettingsDep, actor: ActorDep) -> Response:
    AuthService(db, settings).logout(request.cookies.get(SESSION_COOKIE))
    response = redirect("/login", flash=("info", "auth.logout.done"))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


def password_page_response(
    page: Page,
    db: Session,
    settings: Settings,
    auth: ResolvedSession,
    errors: list[str],
    *,
    email_errors: dict[str, str] | None = None,
    email_value: str | None = None,
) -> Response:
    reset = PasswordResetService(db, settings)
    return page.render(
        "core/password.html",
        status_code=400 if errors or email_errors else 200,
        errors=errors,
        email_errors=email_errors or {},
        email_value=(auth.user.email or "") if email_value is None else email_value,
        reset_available=reset.available(),
        recovery_channels=[c.label_key for _, c in reset.other_channels(auth.user).values()],
        sessions=AuthService(db, settings).sessions(auth.user.id),
        current_session=auth.session.id,
        device=describe_user_agent,
    )


@web.get("/account/password")
def password_page(
    page: PageDep, db: DbSession, settings: SettingsDep, auth: Auth, actor: ActorDep
) -> Response:
    return password_page_response(page, db, settings, auth, [])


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
            auth.user,
            current_password,
            new_password,
            keep_session=auth.session.id,
            ip=client_ip(request),
        )
    if errors:
        return password_page_response(page, db, settings, auth, errors)
    return redirect("/", flash=("success", "auth.password.changed"))


@web.post("/account/sessions/revoke-others")
def sessions_revoke_others(
    db: DbSession, settings: SettingsDep, auth: Auth, actor: ActorDep
) -> Response:
    AuthService(db, settings).revoke_others(auth.user, current=auth.session.id)
    return redirect("/account/password", flash=("success", "auth.sessions.revoked_others"))


@web.post("/account/sessions/{public_id}/revoke")
def session_revoke(
    public_id: str, db: DbSession, settings: SettingsDep, auth: Auth, actor: ActorDep
) -> Response:
    done = AuthService(db, settings).revoke_session(auth.user, public_id, current=auth.session.id)
    flash = ("success", "auth.sessions.revoked") if done else ("error", "auth.sessions.not_found")
    return redirect("/account/password", flash=flash)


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
        email=auth.user.email,
        role=auth.role.value,
        club_role=auth.club_role.value if auth.club_role else None,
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
        token = _login(db, settings, body.username, body.password, request)
    except AuthError as e:
        t = get_translator(settings.default_locale)
        answer = {"detail": e.text(t.gettext), "code": e.key, **e.params}
        if e.new_device is not False:
            # The page /login sends the link; an API client is told whether one can go.
            answer["link_available"] = bool(e.new_device)
        return _refused(JSONResponse(answer, status_code=400), e, settings)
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
    set_session_cookie(response, token, settings)
    signed_in(request, response, db, settings, token)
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
    request: Request,
    body: PasswordChangeIn,
    db: DbSession,
    settings: SettingsDep,
    auth: Auth,
    actor: ActorDep,
) -> Response:
    user: User = auth.user
    errors = AuthService(db, settings).change_password(
        user,
        body.current_password,
        body.new_password,
        keep_session=auth.session.id,
        ip=client_ip(request),
    )
    if errors:
        return JSONResponse({"detail": "invalid", "errors": errors}, status_code=400)
    return Response(status_code=204)


def _session_out(sess: UserSession, current: str) -> SessionOut:
    return SessionOut(
        id=sess.public_id,
        device=describe_user_agent(sess.user_agent),
        ip=sess.ip,
        created_at=sess.created_at,
        last_seen_at=sess.last_seen_at,
        current=sess.id == current,
    )


@api.get("/sessions", response_model=list[SessionOut])
def api_sessions(
    db: DbSession, settings: SettingsDep, auth: Auth, actor: ActorDep
) -> list[SessionOut]:
    """The devices this user is signed in on (the current one is marked)."""
    rows = AuthService(db, settings).sessions(auth.user.id)
    return [_session_out(s, auth.session.id) for s in rows]


@api.post("/sessions/revoke-others")
def api_sessions_revoke_others(
    db: DbSession, settings: SettingsDep, auth: Auth, actor: ActorDep
) -> dict[str, int]:
    count = AuthService(db, settings).revoke_others(auth.user, current=auth.session.id)
    return {"revoked": count}


@api.delete("/sessions/{public_id}", status_code=204, responses={404: {}})
def api_session_revoke(
    public_id: str, db: DbSession, settings: SettingsDep, auth: Auth, actor: ActorDep
) -> Response:
    if not AuthService(db, settings).revoke_session(auth.user, public_id, current=auth.session.id):
        return JSONResponse({"detail": "not found"}, status_code=404)
    return Response(status_code=204)


# 2FA routes live in their own module; mounting them here keeps main.py unchanged.
web.include_router(twofactor_web)
api.include_router(twofactor_api)
web.include_router(reset_web)
web.include_router(protection_web)
api.include_router(protection_api)
api.include_router(reset_api)
