"""Application factory."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from anyio import to_thread
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import DataError, SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import Scope

from app.core import i18n, migrate, options, settings_nav
from app.core.admin import router as admin_router
from app.core.audit.service import install_audit_hooks
from app.core.auth import club_switch_router
from app.core.auth import router as auth_router
from app.core.auth.confirm import ConfirmationRequired
from app.core.auth.confirm_router import confirmation_response
from app.core.auth.deps import (
    PRE_SESSION_COOKIE,
    SESSION_COOKIE,
    CsrfError,
    NotAuthenticated,
    PasswordChangeRequired,
    get_actor,
    module_guard,
    require_module_area,
    verify_csrf,
)
from app.core.auth.second_step import SETUP_PATH, SecondStepRequired
from app.core.auth.service import AuthService
from app.core.backup import configure_backups, start_backup_scheduler, stop_backup_scheduler
from app.core.backup import mirror as backup_mirror
from app.core.changes import router as changes_router
from app.core.config import Settings, get_settings
from app.core.db import get_db, init_db
from app.core.errors import NeedsConfirmation, ValidationFailed
from app.core.events.bus import bus
from app.core.invitations import router as invitations_router
from app.core.invitations.links import install_log_mask
from app.core.jobs import start_job_scheduler, stop_job_scheduler
from app.core.logs import configure_logging
from app.core.modules.registry import registry
from app.core.rbac.service import PermissionDenied
from app.core.setup import router as setup_router
from app.core.setup import service as setup_service
from app.core.setup import storage_router
from app.core.storage import StorageFull, configure_storage
from app.core.tenancy import NotFound
from app.core.version import APP_VERSION
from app.core.web import account as account_router
from app.core.web import branding as branding_router
from app.core.web import help as help_router
from app.core.web import prefs as prefs_router
from app.core.web import pwa as pwa_router
from app.core.web import saved_filters as saved_filters_router
from app.core.web import search as search_router
from app.core.web import tours as tours_router
from app.core.web.body_limit import MB, BodyLimitMiddleware, build_limits
from app.core.web.failures import UnhandledErrors
from app.core.web.in_turn import InTurnMiddleware
from app.core.web.log_mask import install_query_mask
from app.core.web.public import mount_public_routers
from app.core.web.readable import readable_text
from app.core.web.templating import Page, init_templates, login_redirect, templates

log = logging.getLogger("scm")

ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = ROOT / "static"

CSP = "; ".join(
    [
        "default-src 'self'",
        # Alpine.js evaluates directive expressions, which requires 'unsafe-eval'.
        "script-src 'self' 'unsafe-eval'",
        # No style attributes and no <style> in the pages: the offline page, which stands
        # alone, names the hash of its own (``app.core.web.pwa``).
        "style-src 'self'",
        "img-src 'self' data: blob:",
        "font-src 'self'",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ]
)
DOCS_CSP = CSP.replace(
    "script-src 'self' 'unsafe-eval'", "script-src 'self' 'unsafe-inline'"
).replace("style-src 'self'", "style-src 'self' 'unsafe-inline'")


def _is_api(request: Request) -> bool:
    return request.url.path.startswith("/api/")


SETUP_EXEMPT = ("/setup", "/static/", "/healthz", "/api/", *pwa_router.PUBLIC_PATHS)
# What still answers while the database is not at the version of the code.
UPDATING_EXEMPT = ("/static/", "/healthz")
UPDATING_RETRY_SECONDS = "60"


def security_headers(path: str, settings: Settings) -> dict[str, str]:
    """The headers of every answer, unless the answer set a value of its own."""
    headers = {
        "Content-Security-Policy": DOCS_CSP if path == "/api/docs" else CSP,
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "same-origin",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
        "Cross-Origin-Opener-Policy": "same-origin",
    }
    if settings.secure_cookies:
        headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if not path.startswith("/static/"):
        headers["Cache-Control"] = "no-store"
    return headers


def _notice(
    settings: Settings,
    status: int,
    kind: str,
    title_key: str,
    text_key: str,
    *,
    retry: bool = False,
    **values: object,
) -> Response:
    """A page that needs neither the database nor a user (``core/notice.html``)."""
    t = i18n.get_translator(settings.default_locale)
    link = {"href": "", "label": t.gettext("pwa.offline.retry")} if retry else None
    html = (
        templates()
        .get_template("core/notice.html")
        .render(
            {
                "_": t.gettext,
                "lang": t.lang,
                "kind": kind,
                "title": t.gettext(title_key),
                "text": t.gettext(text_key, **values),
                "link": link,
            }
        )
    )
    return HTMLResponse(html, status_code=status)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    settings.ensure_dirs()
    configure_logging(debug=settings.env == "dev")

    init_db(settings.db_url)
    configure_storage(settings)
    configure_backups(settings)
    install_audit_hooks()
    bus.clear()
    registry.load(settings.modules)
    # Asked once, here. A database that is not at the version of this code (the update
    # stopped half way, the migrations did not run) is not served: every page would fail
    # in its own way. Nothing runs in the background on it either.
    database_current = migrate.database_current(settings)
    if not database_current:
        log.error(
            "The database is not at the version of this program. Nothing is served until "
            "`python -m app.cli db upgrade` has run and the program is started again."
        )
    # A new application: nothing cached about the clubs of another one, and a duplicate
    # or misplaced club option stops the start instead of failing every request.
    options.reset_cache()
    options.declared()
    # A settings page without a section, a lead or an audience stops the start too.
    settings_nav.check()
    i18n.setup(
        [settings.default_locale],
        [setup_service.LOCALE_DIR, *(m.locale_dir for m in registry.all() if m.locale_dir)],
    )
    init_templates()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        to_thread.current_default_thread_limiter().total_tokens = settings.request_threads
        if not database_current:
            yield
            return
        for spec in registry.all():
            if spec.on_startup:
                spec.on_startup()
        if setup_service.needs_setup_now():
            setup_service.ensure_code(settings)
        backup_mirror.start_worker()
        backup_scheduler = start_backup_scheduler(settings)
        job_scheduler = start_job_scheduler(settings, registry)
        yield
        stop_job_scheduler(job_scheduler)
        stop_backup_scheduler(backup_scheduler)
        backup_mirror.stop_worker()

    app = FastAPI(
        title="Sport Club Manager API",
        version=APP_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/v1/openapi.json" if settings.api_docs else None,
        dependencies=[Depends(verify_csrf), Depends(readable_text)],
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.database_current = database_current
    app.state.body_limits = build_limits(settings, registry.all())

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> JSONResponse:
        """Liveness/readiness for Docker HEALTHCHECK: no auth, no data, one trivial query.
        The reason says which kind of trouble, never what is in the database."""
        if not database_current:
            return JSONResponse({"status": "error", "reason": "database_version"}, 503)
        try:
            with get_db().session() as s:
                s.execute(text("SELECT 1"))
        except SQLAlchemyError:
            return JSONResponse({"status": "error"}, status_code=503)
        return JSONResponse({"status": "ok"})

    app.include_router(auth_router.web)
    app.include_router(auth_router.api)
    app.include_router(club_switch_router.web)
    app.include_router(club_switch_router.api)
    app.include_router(admin_router.web)
    app.include_router(admin_router.api)
    install_log_mask()
    install_query_mask()
    app.include_router(invitations_router.web)
    app.include_router(invitations_router.api)
    app.include_router(changes_router.web)
    app.include_router(changes_router.api)
    app.include_router(setup_router.web)
    app.include_router(storage_router.web)
    app.include_router(storage_router.api)
    app.include_router(prefs_router.web)
    app.include_router(tours_router.web)
    app.include_router(saved_filters_router.web)
    app.include_router(pwa_router.web)
    app.include_router(help_router.web)
    app.include_router(help_router.api)
    # The shell (stage 2): each router is filled by its own task, none of them here.
    app.include_router(account_router.web)
    app.include_router(search_router.web)
    app.include_router(branding_router.web)

    # Pages without signing in (``app.core.web.public``): no module guard, the routes
    # check the link and the module themselves.
    mount_public_routers(app, registry)

    # A request tries the routes one after another. The families open the cabinet all at once,
    # so its routes stand first; no other module answers at the same addresses.
    for spec in sorted(registry.all(), key=lambda s: s.name != "portal"):
        # The module first (absent when off), then an administrator's right for the
        # module's settings pages (owner's decision Q8).
        guard = [Depends(module_guard(spec.name)), Depends(require_module_area)]
        if spec.web_router is not None:
            app.include_router(spec.web_router, dependencies=guard)
        if spec.api_router is not None:
            app.include_router(spec.api_router, prefix="/api/v1", dependencies=guard)

    if settings.api_docs:
        # ``get_actor``: signed in, and not an account of an athlete.
        @app.get("/api/docs", include_in_schema=False, dependencies=[Depends(get_actor)])
        def swagger() -> HTMLResponse:
            return get_swagger_ui_html(
                openapi_url="/api/v1/openapi.json",
                title="Sport Club Manager API",
                swagger_js_url="/static/vendor/swagger-ui-bundle.js",
                swagger_css_url="/static/vendor/swagger-ui.css",
                swagger_favicon_url="/static/img/favicon.svg",
            )

    _install_middleware(app, settings)
    _install_handlers(app, settings)
    return app


def _install_middleware(app: FastAPI, settings: Settings) -> None:
    # The last one added is the first to see a request.
    @app.middleware("http")
    async def first_run_setup(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        path = request.url.path
        if (
            request.method == "GET"
            and not path.startswith(SETUP_EXEMPT)
            and setup_service.needs_setup_now()
        ):
            return RedirectResponse("/setup", status_code=303)
        return await call_next(request)

    if not app.state.database_current:

        @app.middleware("http")
        async def being_updated(
            request: Request, call_next: Callable[[Request], Awaitable[Response]]
        ) -> Response:
            if request.url.path.startswith(UPDATING_EXEMPT):
                return await call_next(request)
            response: Response
            if _is_api(request):
                response = JSONResponse({"detail": "updating"}, status_code=503)
            else:
                response = _notice(
                    settings, 503, "updating", "updating.title", "updating.text", retry=True
                )
            response.headers["Retry-After"] = UPDATING_RETRY_SECONDS
            return response

    def unhandled(request: Request) -> Response:
        if _is_api(request):
            return JSONResponse({"detail": "internal_error"}, status_code=500)
        try:
            return _error_page(request, settings, 500, "common.error")
        except Exception:  # the page itself needs the database: say it without one
            return _notice(settings, 500, "error", "common.error", "error.hint")

    # Inside the headers, so the answer to an error has them too. Production keeps the
    # error to its own log line; elsewhere it is raised on for the developer to see.
    app.add_middleware(UnhandledErrors, answer=unhandled, reraise=settings.env != "prod")

    @app.middleware("http")
    async def add_security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        for name, value in security_headers(request.url.path, settings).items():
            response.headers.setdefault(name, value)
        nonce = getattr(request.state, "pre_nonce", None)
        if nonce and not request.cookies.get(PRE_SESSION_COOKIE):
            response.set_cookie(
                PRE_SESSION_COOKIE,
                nonce,
                httponly=True,
                samesite="lax",
                secure=settings.secure_cookies,
                max_age=86400,
            )
        return response

    def too_large(scope: Scope, limit: int) -> Response:
        path = scope["path"]
        response: Response
        if path.startswith("/api/"):
            response = JSONResponse({"detail": "too_large"}, status_code=413)
        else:
            response = _notice(
                settings,
                413,
                "too-large",
                "error.too_large.title",
                "error.too_large.text",
                mb=limit // MB,
            )
        # In front of everything, the headers included: it adds them itself.
        response.headers.update(security_headers(path, settings))
        return response

    def session_in_use(cookie: str) -> bool:
        db = get_db().session()
        try:
            resolved = AuthService(db, settings).resolve(cookie)
            return resolved is not None and not resolved.session.pending_2fa
        except SQLAlchemyError:
            return False
        finally:
            db.close()

    app.add_middleware(InTurnMiddleware, specs=registry.all())

    async def signed_in(scope: Scope) -> bool:
        cookie = Request(scope).cookies.get(SESSION_COOKIE)
        return bool(cookie) and await run_in_threadpool(session_in_use, str(cookie))

    app.add_middleware(
        BodyLimitMiddleware,
        limits=app.state.body_limits,
        refuse=too_large,
        signed_in=signed_in,
    )


def _error_page(request: Request, settings: Settings, status: int, key: str) -> Response:
    db = get_db().session()
    try:
        page = Page(request, db, settings, getattr(request.state, "auth", None))
        # "About this page" would lead to a chapter the person may not read either.
        return page.render(
            "core/error.html",
            status_code=status,
            status=status,
            message_key=key,
            manual_href="/help",
        )
    finally:
        db.close()


def _install_handlers(app: FastAPI, settings: Settings) -> None:
    @app.exception_handler(NotAuthenticated)
    async def _unauth(request: Request, _exc: NotAuthenticated) -> Response:
        if _is_api(request):
            return JSONResponse({"detail": "not_authenticated"}, status_code=401)
        if request.headers.get("HX-Request") == "true":
            return Response(status_code=204, headers={"HX-Redirect": "/login"})
        path = request.url.path
        if request.method == "GET" and request.url.query:  # whose page, which tab or filter
            path = f"{path}?{request.url.query}"
        return login_redirect(path)

    @app.exception_handler(PasswordChangeRequired)
    async def _pw_change(request: Request, _exc: PasswordChangeRequired) -> Response:
        if _is_api(request):
            return JSONResponse({"detail": "password_change_required"}, status_code=403)
        if request.headers.get("HX-Request") == "true":
            return Response(status_code=204, headers={"HX-Redirect": "/account/password"})
        return RedirectResponse("/account/password", status_code=303)

    @app.exception_handler(SecondStepRequired)
    async def _second_step(request: Request, _exc: SecondStepRequired) -> Response:
        if _is_api(request):
            return JSONResponse({"detail": "two_factor_setup_required"}, status_code=403)
        if request.headers.get("HX-Request") == "true":
            return Response(status_code=204, headers={"HX-Redirect": SETUP_PATH})
        return RedirectResponse(SETUP_PATH, status_code=303)

    @app.exception_handler(ConfirmationRequired)
    async def _confirm(request: Request, exc: ConfirmationRequired) -> Response:
        return await confirmation_response(request, settings, exc)

    @app.exception_handler(PermissionDenied)
    async def _denied(request: Request, exc: PermissionDenied) -> Response:
        if _is_api(request):
            body = {"detail": "forbidden", "permission": exc.permission}
            if exc.message_key:
                body["message"] = exc.message_key
            return JSONResponse(body, status_code=403)
        return _error_page(request, settings, 403, exc.message_key or "error.forbidden")

    @app.exception_handler(CsrfError)
    async def _csrf(request: Request, _exc: CsrfError) -> Response:
        if _is_api(request):
            return JSONResponse({"detail": "csrf_failed"}, status_code=403)
        return _error_page(request, settings, 403, "error.csrf")

    @app.exception_handler(NotFound)
    async def _not_found(request: Request, exc: NotFound) -> Response:
        if _is_api(request):
            return JSONResponse({"detail": "not_found"}, status_code=404)
        if request.headers.get("Sec-Fetch-Dest") == "image":  # nobody reads a page there
            return Response(status_code=404)
        return _error_page(request, settings, 404, exc.message_key)

    @app.exception_handler(ValidationFailed)
    async def _invalid(request: Request, exc: ValidationFailed) -> Response:
        if _is_api(request):
            if isinstance(exc, NeedsConfirmation):
                return JSONResponse({"detail": exc.code, **exc.payload}, 409)
            return JSONResponse({"detail": "validation_error", "errors": exc.errors}, 422)
        if isinstance(exc, StorageFull):
            # A form that does not show field errors itself: say why the file was refused.
            return _error_page(request, settings, 507, "storage.error.disk_full")
        return _error_page(request, settings, 400, "error.bad_request")

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> Response:
        if _is_api(request):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        key = {404: "error.not_found", 403: "error.forbidden"}.get(exc.status_code, "common.error")
        return _error_page(request, settings, exc.status_code, key)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> Response:
        if _is_api(request):
            # The errors quote what was sent, and that may be a file where a text belongs.
            errors = json.loads(json.dumps(exc.errors(), default=str))
            return JSONResponse({"detail": "validation_error", "errors": errors}, 422)
        # Web forms validate user input themselves; reaching here means a tampered request.
        return _error_page(request, settings, 400, "error.bad_request")

    @app.exception_handler(DataError)
    async def _refused_by_the_database(request: Request, exc: DataError) -> Response:
        """PostgreSQL does not take a value SQLite would have stored: a zero byte in a text,
        a text longer than its column, a number out of range. Logged, because a form or a
        schema should have said it first."""
        # The statement without its values (``hide_parameters``): the fault may be ours.
        what = (exc.statement or "")[:500]
        log.warning(
            "%s %s: the database refused a value: %s", request.method, request.url.path, what
        )
        log.debug("The refused value", exc_info=exc)
        if _is_api(request):
            return JSONResponse({"detail": "validation_error", "errors": {}}, 422)
        return _error_page(request, settings, 400, "error.bad_request")


app_factory = create_app
