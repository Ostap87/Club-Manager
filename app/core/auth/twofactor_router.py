"""2FA routes: second login step, own-account setup, admin reset (web + JSON API).

Mounted through ``app.core.auth.router`` (``web`` / ``api``), so ``main.py`` needs no change.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.auth import second_step
from app.core.auth.confirm import Confirmed, check_confirmed, ensure_confirmed
from app.core.auth.deps import (
    SESSION_COOKIE,
    AdminActor,
    AdminArea,
    DbSession,
    NotAuthenticated,
    SettingsDep,
    client_ip,
    get_actor,
    get_settings_dep,
    safe_next,
    set_session_cookie,
)
from app.core.auth.devices import DEVICE_COOKIE, signed_in
from app.core.auth.reset import restored_letters, send_letters
from app.core.auth.service import AuthError, AuthService, ResolvedSession
from app.core.auth.twofactor import TwoFactorError, TwoFactorService
from app.core.config import Settings
from app.core.context import Actor, acting_as
from app.core.i18n import get_translator
from app.core.models import User, UserClub
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/2fa", tags=["auth"])


# ---- session resolution -------------------------------------------------------------------


def resolve_any(request: Request, db: DbSession, settings: SettingsDep) -> ResolvedSession | None:
    """The current session, full or pending (``optional_auth`` hides pending ones)."""
    if hasattr(request.state, "auth_any"):
        cached: ResolvedSession | None = request.state.auth_any
        return cached
    resolved = AuthService(db, settings).resolve(request.cookies.get(SESSION_COOKIE))
    request.state.auth_any = resolved
    return resolved


AnyAuth = Annotated[ResolvedSession | None, Depends(resolve_any)]


def _pending_code(auth: ResolvedSession | None) -> ResolvedSession | None:
    """A session waiting for the TOTP / recovery code."""
    if auth is not None and auth.session.pending_2fa and auth.user.totp_enabled:
        return auth
    return None


def _pending_setup(auth: ResolvedSession | None) -> ResolvedSession | None:
    """A session of an admin who must set up 2FA before going anywhere."""
    if auth is not None and auth.session.pending_2fa and not auth.user.totp_enabled:
        return auth
    return None


def pending_target(auth: ResolvedSession | None) -> str | None:
    if _pending_code(auth):
        return "/login/2fa"
    if _pending_setup(auth):
        return "/account/2fa"
    return None


def _account_actor(request: Request, auth: ResolvedSession, db: Session) -> Actor:
    """Actor for own-account actions: the normal one for a full session, a minimal one
    (for audit only) while an admin is in forced setup."""
    if not auth.session.pending_2fa:
        return get_actor(request, auth, db)
    return Actor(
        auth.user.id,
        auth.user.display_name,
        auth.session.club_id,
        auth.role,
        auth.user.is_superadmin,
        ip=client_ip(request),
    )


def _device(request: Request, db: Session, auth: ResolvedSession) -> str | None:
    """The known device of the browser that finishes a sign-in: it is judged by its own
    wrong tries (``AuthService.trusted_device``)."""
    service = AuthService(db, get_settings_dep(request))
    return service.trusted_device(auth.user, request.cookies.get(DEVICE_COOKIE))


def _own_auth(auth: AnyAuth) -> ResolvedSession:
    """Full session or forced-setup session; anything else is not signed in."""
    if auth is None or _pending_code(auth) is not None:
        raise NotAuthenticated()
    return auth


OwnAuth = Annotated[ResolvedSession, Depends(_own_auth)]


async def _sure_own_auth(
    request: Request, db: DbSession, settings: SettingsDep, auth: OwnAuth
) -> ResolvedSession:
    """The same for setting two-step sign-in up: a session left open must not be enough to
    put somebody else's phone on the account. A sign-in that waits for the setup has just
    given the password."""
    if not auth.session.pending_2fa:
        await run_in_threadpool(_account_actor, request, auth, db)
        await check_confirmed(request, db, settings, auth)
    return auth


SureOwnAuth = Annotated[ResolvedSession, Depends(_sure_own_auth)]


# ---- web: second login step ----------------------------------------------------------------


@web.get("/login/2fa")
def login_2fa_page(page: PageDep, auth: AnyAuth, next: str | None = None) -> Response:
    if _pending_code(auth) is None:
        return RedirectResponse("/login", status_code=303)
    return page.render("core/login_2fa.html", next=safe_next(next), error=None)


@web.post("/login/2fa")
def login_2fa_submit(
    request: Request,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    auth: AnyAuth,
    code: Annotated[str, Form(max_length=32)] = "",
    next: Annotated[str, Form()] = "/",
) -> Response:
    pending = _pending_code(auth)
    if pending is None:
        return redirect("/login", flash=("info", "auth.2fa.expired"))
    try:
        token = TwoFactorService(db, settings).complete_login(
            pending.session, pending.user, code, client_ip(request), _device(request, db, pending)
        )
    except AuthError as e:
        return page.render(
            "core/login_2fa.html",
            status_code=400,
            next=safe_next(next),
            error=e.key,
            error_text=e.text(page.t.gettext),
        )
    response = redirect(safe_next(next), htmx=page.is_htmx)
    set_session_cookie(response, token, settings)
    signed_in(request, response, db, settings, token)
    return response


@web.post("/login/2fa/cancel")
def login_2fa_cancel(db: DbSession, settings: SettingsDep, auth: AnyAuth) -> Response:
    """Abandon the second step: drop the pending session and start over."""
    if auth is not None and auth.session.pending_2fa:
        AuthService(db, settings).drop_session(auth.session.id)
        db.commit()
    response = redirect("/login")
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


# ---- web: own account -----------------------------------------------------------------------


def _render_account(
    page: PageDep,
    db: Session,
    settings: Settings,
    auth: ResolvedSession,
    *,
    status_code: int = 200,
    **ctx: Any,
) -> Response:
    svc = TwoFactorService(db, settings)
    forced = ctx.pop("forced", None)
    if forced is None:
        forced = _led_here(db, settings, auth)
    return page.render(
        "core/account_2fa.html",
        status_code=status_code,
        status=svc.status(auth.user, auth.session.club_id),
        forced=forced,
        base_template="core/auth_shell.html" if forced else "core/layout.html",
        account=auth.user,
        pending=auth.session.pending_2fa,
        continue_url="/" if forced else None,
        **ctx,
    )


def _led_here(db: Session, settings: Settings, auth: ResolvedSession) -> bool:
    """Nothing else opens until two-step sign-in is set up: a sign-in that waits for it,
    or an open session whose days are over."""
    return _pending_setup(auth) is not None or second_step.blocks(
        db, settings, auth.user, auth.session
    )


@web.get("/account/2fa")
def account_2fa(
    request: Request, page: PageDep, db: DbSession, settings: SettingsDep, auth: OwnAuth
) -> Response:
    _account_actor(request, auth, db)
    setup = None
    if _led_here(db, settings, auth):
        if not auth.session.pending_2fa:
            ensure_confirmed(auth)  # the page shows the key
        setup = TwoFactorService(db, settings).setup_info(auth.user)
    return _render_account(page, db, settings, auth, setup=setup)


@web.post("/account/2fa/setup")
def account_2fa_setup(
    request: Request, page: PageDep, db: DbSession, settings: SettingsDep, auth: SureOwnAuth
) -> Response:
    _account_actor(request, auth, db)
    try:
        setup = TwoFactorService(db, settings).setup_info(auth.user, fresh=True)
    except TwoFactorError as e:
        return _render_account(page, db, settings, auth, status_code=400, error=e.key)
    return _render_account(page, db, settings, auth, setup=setup)


@web.post("/account/2fa/confirm")
def account_2fa_confirm(
    request: Request,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    auth: SureOwnAuth,
    code: Annotated[str, Form(max_length=32)] = "",
) -> Response:
    actor = _account_actor(request, auth, db)
    svc = TwoFactorService(db, settings)
    forced = _pending_setup(auth) is not None  # decide before confirm() enables 2FA
    led = _led_here(db, settings, auth)
    club_id = auth.session.club_id
    try:
        with acting_as(actor):
            codes = svc.confirm(auth.user, code, client_ip(request), auth.session)
    except TwoFactorError as e:
        return _render_account(
            page,
            db,
            settings,
            auth,
            status_code=400,
            error=e.key,
            error_params=e.params,
            setup=svc.waiting(auth.user),
        )
    if forced:
        token = svc.finish_forced_setup(
            auth.session, auth.user, client_ip(request), _device(request, db, auth)
        )
        response = page.render(
            "core/account_2fa.html",
            status=svc.status(auth.user, club_id),
            forced=True,
            base_template="core/auth_shell.html",
            account=auth.user,
            codes=codes,
            continue_url="/",
            sessions_ended=svc.sessions_ended,
        )
        set_session_cookie(response, token, settings)
        signed_in(request, response, db, settings, token, just_set_up=True)
        return response
    return _render_account(
        page, db, settings, auth, codes=codes, forced=led, sessions_ended=svc.sessions_ended
    )


@web.post("/account/2fa/recovery-codes")
def account_2fa_regenerate(
    request: Request,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    auth: OwnAuth,
    code: Annotated[str, Form(max_length=32)] = "",
) -> Response:
    _account_actor(request, auth, db)
    try:
        codes = TwoFactorService(db, settings).regenerate_codes(
            auth.user, code, client_ip(request), auth.session
        )
    except TwoFactorError as e:
        return _render_account(page, db, settings, auth, status_code=400, error=e.key)
    return _render_account(page, db, settings, auth, codes=codes)


@web.post("/account/2fa/disable")
def account_2fa_disable(
    request: Request,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    auth: OwnAuth,
    password: Annotated[str, Form(max_length=1024)] = "",
    code: Annotated[str, Form(max_length=32)] = "",
) -> Response:
    _account_actor(request, auth, db)
    try:
        _disable(db, settings, auth, password, code, client_ip(request))
    except TwoFactorError as e:
        return _render_account(page, db, settings, auth, status_code=400, error=e.key)
    return redirect("/account/2fa", flash=("success", "auth.2fa.disabled"))


@web.post("/account/2fa/replace")
def account_2fa_replace(
    request: Request,
    page: PageDep,
    db: DbSession,
    settings: SettingsDep,
    auth: OwnAuth,
    password: Annotated[str, Form(max_length=1024)] = "",
    code: Annotated[str, Form(max_length=32)] = "",
) -> Response:
    """Another phone: its QR code is shown; the old one works until the new one gives a
    right code."""
    _account_actor(request, auth, db)
    svc = TwoFactorService(db, settings)
    try:
        setup = svc.replace(auth.user, password, code, client_ip(request), auth.session)
    except TwoFactorError as e:
        return _render_account(page, db, settings, auth, status_code=400, error=e.key)
    return _render_account(page, db, settings, auth, setup=setup)


@web.post("/account/2fa/later")
def account_2fa_later(
    request: Request, page: PageDep, db: DbSession, settings: SettingsDep, auth: OwnAuth
) -> Response:
    """Put the reminder off until tomorrow, or decline the invitation."""
    _account_actor(request, auth, db)
    if not auth.session.pending_2fa:
        second_step.put_off(db, settings, auth.user, auth.session.club_id, page.today())
        db.commit()
    return redirect("/", htmx=page.is_htmx)


def _disable(
    db: Session, settings: Settings, auth: ResolvedSession, password: str, code: str, ip: str
) -> None:
    if AuthService(db, settings).must_use_2fa(auth.user, auth.session.club_id):
        raise TwoFactorError("auth.2fa.required_cannot_disable")
    TwoFactorService(db, settings).disable(auth.user, password, code, ip, auth.session)


# ---- web: admin reset -----------------------------------------------------------------------


def _manageable_users(db: Session, settings: Settings, actor: Actor) -> list[tuple[User, bool]]:
    stmt = select(User).where(User.deleted_at.is_(None)).order_by(User.display_name)
    if not actor.is_superadmin:
        # The super-administrator is never shown to anyone else (owner's decision Q8).
        stmt = stmt.join(UserClub, UserClub.user_id == User.id).where(
            UserClub.club_id == actor.club_id, User.is_superadmin.is_(False)
        )
    svc = TwoFactorService(db, settings)
    return [(u, svc.can_reset(actor, u)) for u in db.scalars(stmt).unique().all()]


def _reset_target(db: Session, actor: Actor, user_id: str) -> User:
    """The account whose two-step sign-in is reset; the super-administrator's is not
    found by anyone else, as on the users page."""
    target = db.get(User, user_id)
    if target is None or (target.is_superadmin and not actor.is_superadmin):
        raise HTTPException(status_code=404)
    return target


@web.get("/admin/2fa", dependencies=[AdminArea])
def admin_2fa(page: PageDep, db: DbSession, settings: SettingsDep, actor: AdminActor) -> Response:
    return page.render(
        "core/admin_2fa.html", users=_manageable_users(db, settings, actor), tab="2fa"
    )


@web.post("/admin/2fa/{user_id}/reset", dependencies=[AdminArea])
def admin_2fa_reset(
    user_id: str,
    db: DbSession,
    settings: SettingsDep,
    actor: AdminActor,
    tasks: BackgroundTasks,
    _confirmed: Confirmed,
) -> Response:
    target = _reset_target(db, actor, user_id)
    svc = TwoFactorService(db, settings)
    try:
        svc.reset(actor, target)
    except TwoFactorError as e:
        return redirect("/admin/2fa", flash=("error", e.key))
    if _told_restored(db, settings, tasks, svc, target):
        # The page of the person shows the address the account has now.
        return redirect(f"/admin/users/{user_id}", flash=("warning", "auth.2fa.reset_ways_back"))
    return redirect("/admin/2fa", flash=("success", "auth.2fa.reset_done"))


def _told_restored(
    db: Session, settings: Settings, tasks: BackgroundTasks, svc: TwoFactorService, target: User
) -> bool:
    """The reset put back an address or a chat that a new device had set: both addresses
    are told. True when something went back."""
    letters = restored_letters(db, settings, target, svc.restored)
    if letters:
        tasks.add_task(send_letters, letters, settings)
    return svc.restored is not None and svc.restored.any


# ---- JSON API -------------------------------------------------------------------------------


class CodeIn(BaseModel):
    code: str = Field(min_length=1, max_length=32)


class DisableIn(BaseModel):
    password: str = Field(min_length=1, max_length=1024)
    code: str = Field(min_length=1, max_length=32)


class StatusOut(BaseModel):
    enabled: bool
    recovery_codes_left: int
    required: bool = Field(description="Obligatory for this account; it cannot be switched off")
    due_at: datetime | None = Field(
        default=None, description="Until when the program works without it"
    )


class SetupOut(BaseModel):
    secret: str
    otpauth_uri: str
    qr_svg: str


class CodesOut(BaseModel):
    recovery_codes: list[str]
    sessions_ended: int = Field(
        default=0,
        description="Other sessions of the account that ended when two-step sign-in went on",
    )


class UserStatusOut(BaseModel):
    id: str
    username: str
    display_name: str
    enabled: bool
    can_reset: bool


def _error(settings: Settings, key: str, status: int = 400, **params: Any) -> JSONResponse:
    t = get_translator(settings.default_locale)
    return JSONResponse({"detail": t.gettext(key, **params), "code": key}, status_code=status)


@api.get("", response_model=StatusOut)
def api_status(request: Request, db: DbSession, settings: SettingsDep, auth: OwnAuth) -> StatusOut:
    _account_actor(request, auth, db)
    s = TwoFactorService(db, settings).status(auth.user, auth.session.club_id)
    return StatusOut(
        enabled=s.enabled,
        recovery_codes_left=s.recovery_codes_left,
        required=s.required,
        due_at=s.due_at,
    )


@api.post("/setup", response_model=SetupOut, responses={400: {}})
def api_setup(
    request: Request, db: DbSession, settings: SettingsDep, auth: SureOwnAuth
) -> Response | SetupOut:
    _account_actor(request, auth, db)
    try:
        info = TwoFactorService(db, settings).setup_info(auth.user, fresh=True)
    except TwoFactorError as e:
        return _error(settings, e.key)
    return SetupOut(secret=info.secret, otpauth_uri=info.uri, qr_svg=info.qr_svg)


@api.post("/confirm", response_model=CodesOut, responses={400: {}})
def api_confirm(
    request: Request, body: CodeIn, db: DbSession, settings: SettingsDep, auth: SureOwnAuth
) -> Response:
    actor = _account_actor(request, auth, db)
    svc = TwoFactorService(db, settings)
    forced = _pending_setup(auth) is not None  # decide before confirm() enables 2FA
    try:
        with acting_as(actor):
            codes = svc.confirm(auth.user, body.code, client_ip(request), auth.session)
    except TwoFactorError as e:
        return _error(settings, e.key, **e.params)
    out = CodesOut(recovery_codes=codes, sessions_ended=svc.sessions_ended)
    response = JSONResponse(out.model_dump())
    if forced:
        token = svc.finish_forced_setup(
            auth.session, auth.user, client_ip(request), _device(request, db, auth)
        )
        set_session_cookie(response, token, settings)
        signed_in(request, response, db, settings, token, just_set_up=True)
    return response


@api.post("/recovery-codes", response_model=CodesOut, responses={400: {}})
def api_regenerate(
    request: Request, body: CodeIn, db: DbSession, settings: SettingsDep, auth: OwnAuth
) -> Response | CodesOut:
    _account_actor(request, auth, db)
    try:
        codes = TwoFactorService(db, settings).regenerate_codes(
            auth.user, body.code, client_ip(request), auth.session
        )
    except TwoFactorError as e:
        return _error(settings, e.key)
    return CodesOut(recovery_codes=codes)


@api.post("/disable", status_code=204, responses={400: {}})
def api_disable(
    request: Request, body: DisableIn, db: DbSession, settings: SettingsDep, auth: OwnAuth
) -> Response:
    _account_actor(request, auth, db)
    try:
        _disable(db, settings, auth, body.password, body.code, client_ip(request))
    except TwoFactorError as e:
        return _error(settings, e.key)
    return Response(status_code=204)


@api.post("/replace", response_model=SetupOut, responses={400: {}})
def api_replace(
    request: Request, body: DisableIn, db: DbSession, settings: SettingsDep, auth: OwnAuth
) -> Response | SetupOut:
    """Another phone: the new key waits for ``/confirm``; until then the old one works."""
    _account_actor(request, auth, db)
    svc = TwoFactorService(db, settings)
    try:
        info = svc.replace(auth.user, body.password, body.code, client_ip(request), auth.session)
    except TwoFactorError as e:
        return _error(settings, e.key)
    return SetupOut(secret=info.secret, otpauth_uri=info.uri, qr_svg=info.qr_svg)


@api.post("/verify", status_code=204, responses={400: {}, 401: {}})
def api_verify(
    request: Request, body: CodeIn, db: DbSession, settings: SettingsDep, auth: AnyAuth
) -> Response:
    """Second login step for API clients (after ``POST /api/v1/auth/login``)."""
    pending = _pending_code(auth)
    if pending is None:
        return _error(settings, "auth.2fa.expired", 401)
    try:
        token = TwoFactorService(db, settings).complete_login(
            pending.session,
            pending.user,
            body.code,
            client_ip(request),
            _device(request, db, pending),
        )
    except AuthError as e:
        t = get_translator(settings.default_locale)
        refusal = {"detail": e.text(t.gettext), "code": e.key, **e.params}
        return JSONResponse(refusal, status_code=400)
    response = Response(status_code=204)
    set_session_cookie(response, token, settings)
    signed_in(request, response, db, settings, token)
    return response


@api.get("/users", response_model=list[UserStatusOut], dependencies=[AdminArea])
def api_users(db: DbSession, settings: SettingsDep, actor: AdminActor) -> list[UserStatusOut]:
    return [
        UserStatusOut(
            id=u.id,
            username=u.username,
            display_name=u.display_name,
            enabled=u.totp_enabled,
            can_reset=ok,
        )
        for u, ok in _manageable_users(db, settings, actor)
    ]


@api.post(
    "/users/{user_id}/reset",
    status_code=204,
    responses={403: {}, 404: {}},
    dependencies=[AdminArea],
)
def api_reset(
    user_id: str,
    db: DbSession,
    settings: SettingsDep,
    actor: AdminActor,
    tasks: BackgroundTasks,
    _confirmed: Confirmed,
) -> Response:
    target = _reset_target(db, actor, user_id)
    svc = TwoFactorService(db, settings)
    try:
        svc.reset(actor, target)
    except TwoFactorError as e:
        return JSONResponse({"detail": "forbidden", "message": e.key}, status_code=403)
    _told_restored(db, settings, tasks, svc, target)
    return Response(status_code=204)
