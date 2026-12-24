"""FastAPI dependencies: authentication, actor binding, CSRF, permissions, module guards."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.audit.service import bind_actor
from app.core.auth import second_step
from app.core.auth.service import AuthService, ResolvedSession, sign, tokens_equal
from app.core.clock import club_context
from app.core.config import Settings
from app.core.context import Actor, ClubContext
from app.core.db import get_session
from app.core.errors import NotAuthenticated as NotAuthenticated
from app.core.models import Role
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.admin_rights import (
    DENIED_MESSAGE,
    HEAD_ONLY_MESSAGE,
    SUPERADMIN_ONLY_MESSAGE,
    UnknownAdminPath,
    has_admin_right,
    module_area_right,
    module_restore_right,
    module_superadmin_only,
    route_right,
)
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.settings_nav import head_only_path
from app.core.ui import blocked_request

API_PREFIX = "/api/v1"
SESSION_COOKIE = "scm_session"
PRE_SESSION_COOKIE = "scm_pre"
CSRF_HEADER = "X-CSRF-Token"
CSRF_FIELD = "csrf_token"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
# JSON-only POSTs reachable before a full session exists (login, 2FA code, forced setup).
CSRF_EXEMPT_JSON_PATHS = frozenset(
    {
        "/api/v1/auth/login",
        "/api/v1/auth/2fa/verify",
        "/api/v1/auth/2fa/setup",
        "/api/v1/auth/2fa/confirm",
        "/api/v1/invitations/accept",
        "/api/v1/auth/password/forgot",
        "/api/v1/auth/password/reset",
    }
)


class CsrfError(Exception):
    pass


class PasswordChangeRequired(Exception):
    """Raised for users with a temporary password on any route except the allowed ones."""


PASSWORD_CHANGE_ALLOWED_PATHS = frozenset(
    {
        "/account/password",
        "/logout",
        "/api/v1/auth/password",
        "/api/v1/auth/logout",
        "/api/v1/auth/me",
    }
)


def get_settings_dep(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


DbSession = Annotated[Session, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings_dep)]


def client_ip(request: Request) -> str:
    # Uvicorn rewrites request.client from X-Forwarded-For only for trusted proxies
    # (--forwarded-allow-ips), so this value cannot be spoofed by clients.
    return request.client.host if request.client else "unknown"


def optional_auth(request: Request, db: DbSession, settings: SettingsDep) -> ResolvedSession | None:
    if hasattr(request.state, "auth"):
        cached: ResolvedSession | None = request.state.auth
        return cached
    resolved = AuthService(db, settings).resolve(request.cookies.get(SESSION_COOKIE))
    if resolved is not None and resolved.session.pending_2fa:
        resolved = None
    request.state.auth = resolved
    return resolved


OptionalAuth = Annotated[ResolvedSession | None, Depends(optional_auth)]


def require_auth(auth: OptionalAuth) -> ResolvedSession:
    if auth is None:
        raise NotAuthenticated()
    return auth


Auth = Annotated[ResolvedSession, Depends(require_auth)]


# What an account of an athlete (or a parent) may open besides the paths the modules
# name in ``ModuleSpec.athlete_paths``: the home page (it sends them to the cabinet),
# their own password and two-step sign-in, signing out.
ATHLETE_PATHS = ("/account", "/logout", "/api/v1/auth", "/help", "/api/v1/help")


def athlete_may_open(path: str) -> bool:
    if path == "/":
        return True
    prefixes = [*ATHLETE_PATHS, *(p for spec in registry.all() for p in spec.athlete_paths)]
    return any(path == p or path.startswith(p.rstrip("/") + "/") for p in prefixes)


def get_actor(request: Request, auth: Auth, db: DbSession) -> Actor:
    if auth.user.must_change_password and request.url.path not in PASSWORD_CHANGE_ALLOWED_PATHS:
        raise PasswordChangeRequired()
    if (
        not auth.user.totp_enabled
        and not second_step.path_allowed(request.url.path)
        and second_step.blocks(db, get_settings_dep(request), auth.user, auth.session)
    ):
        raise second_step.SecondStepRequired()
    # The pages of the staff are closed to athletes here, once, and not route by route:
    # a route that forgot to ask for a permission stays closed too.
    if auth.role == Role.ATHLETE and not athlete_may_open(request.scope["path"]):
        raise PermissionDenied("staff")
    actor = Actor(
        user_id=auth.user.id,
        display_name=auth.user.display_name,
        club_id=auth.session.club_id,
        role=auth.role,
        is_superadmin=auth.user.is_superadmin,
        ip=client_ip(request),
        athlete_id=auth.athlete_id,
        club_role=auth.club_role,
        device_id=auth.session.device_id,
    )
    bind_actor(db, actor)
    request.state.actor = actor
    return actor


ActorDep = Annotated[Actor, Depends(get_actor)]


def get_club_ctx(actor: ActorDep, db: DbSession) -> ClubContext:
    assert actor.club_id is not None
    # The club's time zone is found once per request here (from the options cache, as a
    # rule), so ``ctx.today()`` needs no lookup later. The clock itself is read at each
    # call: a request that runs over midnight sees the new day.
    return club_context(db, actor.club_id, actor)


ClubCtx = Annotated[ClubContext, Depends(get_club_ctx)]


def get_perms(db: DbSession, actor: ActorDep) -> PermissionService:
    return PermissionService(db, actor)


Perms = Annotated[PermissionService, Depends(get_perms)]


def require_permission(permission: str) -> Callable[[PermissionService], PermissionService]:
    def dep(perms: Perms) -> PermissionService:
        perms.require(permission)
        return perms

    return dep


def require_admin(actor: ActorDep) -> Actor:
    if not actor.is_admin:
        raise PermissionDenied("admin")
    return actor


AdminActor = Annotated[Actor, Depends(require_admin)]


def require_admin_area(request: Request, db: DbSession, actor: ActorDep) -> Actor:
    """Router-level dependency of the admin area: the administrator needs the right the
    path names (``app.core.rbac.admin_rights``); a path nobody named a right for is the
    super-administrator's alone."""
    if not actor.is_admin:
        # A head-only page (or its API) refuses everyone else with the same neutral words.
        path = request.scope["path"]
        if head_only_path(path.removeprefix(API_PREFIX)):
            raise PermissionDenied("admin", HEAD_ONLY_MESSAGE)
        raise PermissionDenied("admin")
    try:
        needed = route_right(request.method, request.scope["path"])
    except UnknownAdminPath:
        if not actor.is_superadmin:
            raise PermissionDenied("admin", SUPERADMIN_ONLY_MESSAGE) from None
        return actor
    if needed is not None and not has_admin_right(db, actor, *needed):
        raise PermissionDenied(needed[0], DENIED_MESSAGE)
    return actor


AdminArea = Depends(require_admin_area)


def require_module_area(request: Request, db: DbSession, actor: ActorDep) -> None:
    """Mounted with every module router: a module's settings page that reaches outside
    the club's data needs the administrator's right too (``module_area_right``), and so
    does restoring a deleted record from a module's page (``module_restore_right``). Others
    pass; the route still checks who may use it, so this only narrows. A module page about
    the whole installation (``module_superadmin_only``) is the super-administrator's."""
    if not actor.is_admin:
        return
    path = request.scope["path"]
    if module_superadmin_only(path):
        if not actor.is_superadmin:
            raise PermissionDenied("admin", SUPERADMIN_ONLY_MESSAGE)
        return
    needed = module_area_right(request.method, path)
    if needed is not None and not has_admin_right(db, actor, *needed):
        raise PermissionDenied(needed[0], DENIED_MESSAGE)
    restoring = module_restore_right(request.method, path)
    if restoring is not None and not has_admin_right(db, actor, *restoring):
        raise PermissionDenied(restoring[0], DENIED_MESSAGE)


def module_guard(module: str) -> Callable[..., None]:
    """Router-level dependency: a module disabled for the club/role behaves as absent,
    and so does a page the administrator hid from the user (``app.core.ui``)."""

    def dep(request: Request, db: DbSession, actor: ActorDep) -> None:
        assert actor.club_id is not None
        if not ModuleAccess(db, actor.club_id).is_enabled(module, actor.role):
            raise HTTPException(status_code=404)
        if blocked_request(db, actor, module, request.url.path):
            raise HTTPException(status_code=404)

    return dep


# ---- CSRF ---------------------------------------------------------------------------


def csrf_token_for(request: Request, auth: ResolvedSession | None, settings: Settings) -> str:
    if auth is not None:
        return auth.session.csrf_token
    nonce = request.cookies.get(PRE_SESSION_COOKIE) or getattr(request.state, "pre_nonce", None)
    if not nonce:
        nonce = secrets.token_urlsafe(24)
        request.state.pre_nonce = nonce  # middleware sets the cookie on the response
    return sign(settings.resolved_secret_key(), f"pre:{nonce}")


async def verify_csrf(request: Request, auth: OptionalAuth, settings: SettingsDep) -> None:
    """Global dependency. Unsafe methods need a token bound to the session (or, before
    login, to the pre-session cookie). Sent as X-CSRF-Token header or csrf_token field."""
    if request.method not in UNSAFE_METHODS:
        return
    if request.url.path in CSRF_EXEMPT_JSON_PATHS and request.headers.get(
        "content-type", ""
    ).startswith("application/json"):
        # A cross-site JSON POST needs a CORS preflight, which is never granted.
        return
    sent = request.headers.get(CSRF_HEADER)
    if not sent:
        ctype = request.headers.get("content-type", "")
        if ctype.startswith(("application/x-www-form-urlencoded", "multipart/form-data")):
            form = await request.form()
            value = form.get(CSRF_FIELD)
            sent = value if isinstance(value, str) else None
    expected: str | None
    if auth is not None:
        expected = auth.session.csrf_token
    else:
        nonce = request.cookies.get(PRE_SESSION_COOKIE)
        expected = sign(settings.resolved_secret_key(), f"pre:{nonce}") if nonce else None
    if not tokens_equal(sent, expected):
        raise CsrfError()


def safe_next(value: str | None) -> str:
    """A local path to return to after signing in; anything else becomes ``/``. Not one
    with a backslash or a control character (a tab, a line break, DEL): browsers drop or
    rewrite them, so the address could lead elsewhere, and none belongs in a header."""
    if not value or not value.startswith("/") or value.startswith("//"):
        return "/"
    if "\\" in value or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        return "/"
    return value


def set_session_cookie(response: Response, token: str, settings: Settings) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        max_age=settings.session_ttl_hours * 3600,
        path="/",
    )
