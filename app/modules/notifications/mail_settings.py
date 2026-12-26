"""Settings -> "Автоматичні листи" (`/admin/club-mail`): the club's outgoing mail,
entered once by the super-administrator: the settings serve the whole sign-in process. An
administrator with the right "admin.options" sees them and sends a test letter.

The password is write-only: the page and the API say only whether one is saved and how
long it is. With ``SCM_NOTIFY_SMTP_*`` set on the server the page is read-only.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from fastapi import Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core import mail_errors
from app.core.audit.service import record
from app.core.auth.confirm import Confirmed
from app.core.auth.deps import AdminActor, ClubCtx, DbSession, SettingsDep
from app.core.auth.email import InvalidEmail, normalize_email
from app.core.config import Settings
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.i18n import get_translator
from app.core.mailer import broken_mailboxes
from app.core.models import Club, User
from app.core.modules.registry import ModuleAccess
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect
from app.modules.notifications.models import ClubMail
from app.modules.notifications.outgoing import (
    PRESETS,
    SECURITY,
    TEST_OUTBOX,
    _fernet,
    club_row,
    config_for,
    env_config,
    seal,
    send_mail,
)
from app.modules.notifications.settings import get_notify_settings

web = APIRouter(include_in_schema=False)
api = APIRouter()  # mounted inside the module's "/notifications" API router

PAGE = "/admin/club-mail"
TEXT_LIMIT = {"host": 200, "username": 254, "sender_name": 120}
# Google app passwords are 16 characters (shown as four groups of four).
GMAIL_APP_PASSWORD_LENGTH = 16


class ClubMailService:
    def __init__(self, db: Session, ctx: ClubContext, settings: Settings) -> None:
        self.db = db
        self.ctx = ctx
        self.settings = settings

    def row(self) -> ClubMail | None:
        return club_row(self.db, self.ctx.club_id)

    def state(self) -> dict[str, Any]:
        ns = get_notify_settings()
        row = self.row()
        env = env_config(ns)
        return {
            "from_env": env is not None,
            "env_host": env.host if env else None,
            "configured": config_for(self.db, self.ctx.club_id, ns, self.settings) is not None,
            "dry_run": ns.is_dry_run(self.settings.env),
            "has_password": bool(row and row.password_sealed),
            "password_length": row.password_length if row else None,
            "public_url": bool(self.settings.public_url),
        }

    def save(self, values: dict[str, Any]) -> ClubMail:
        if not self.ctx.actor.is_superadmin:
            raise PermissionDenied("admin.options", "notifications.mail.error.server_locked")
        if env_config(get_notify_settings()) is not None:
            raise ValidationFailed({"_": "notifications.mail.error.from_env"})
        errors: dict[str, str] = {}
        preset = str(values.get("preset") or "gmail")
        if preset not in PRESETS:
            errors["preset"] = "validation.invalid"
            preset = "custom"
        p = PRESETS[preset]
        host = str(values.get("host") or "").strip() if preset == "custom" else p.host
        security = str(values.get("security") or "") if preset == "custom" else p.security
        try:
            port = int(values.get("port") or 0) if preset == "custom" else p.port
        except (TypeError, ValueError):
            port = 0
        if not host or len(host) > TEXT_LIMIT["host"] or any(c in host for c in " /:@"):
            errors["host"] = "notifications.mail.error.host"
        if not 1 <= port <= 65535:
            errors["port"] = "notifications.mail.error.port"
        if security not in SECURITY:
            errors["security"] = "validation.invalid"
        try:
            address = normalize_email(str(values.get("address") or ""))
        except InvalidEmail:
            address = None
        if not address:
            errors["address"] = "auth.email.invalid"
        username = str(values.get("username") or "").strip() or None
        sender = " ".join(str(values.get("sender_name") or "").split()) or None
        for key, value in (("username", username), ("sender_name", sender)):
            if value and len(value) > TEXT_LIMIT[key]:
                errors[key] = "validation.too_long"
        password = str(values.get("password") or "")
        if password and preset == "gmail":
            # Google shows an app password as four groups of four: the spaces (or a line
            # break from copying) are not part of it. Any other length is the normal
            # account password or a typo, which Gmail would only refuse at the first letter.
            password = "".join(password.split())
            if len(password) != GMAIL_APP_PASSWORD_LENGTH:
                errors["password"] = "notifications.mail.error.gmail_app_password"  # noqa: S105
        if len(password) > 256:
            errors["password"] = "validation.too_long"  # noqa: S105 - a message key
        row = self.row()
        # The stored password is kept only for the destination it was typed for: a new
        # server, port, encryption or login needs it typed again, so it can never be sent
        # somewhere else. A local server without encryption may need no password at all.
        same_place = row is not None and (
            row.host,
            row.port,
            row.security,
            row.username or row.address,
        ) == (host, port, security, username or address)
        keep = not password and same_place and bool(row and row.password_sealed)
        if not password and not keep and security != "none":
            errors["password"] = (
                "notifications.mail.error.password_again"
                if row is not None and row.password_sealed
                else "notifications.mail.error.password"
            )
        if errors:
            raise ValidationFailed(errors)
        assert address is not None
        if row is None:
            row = ClubMail(club_id=self.ctx.club_id, host=host, address=address)
            self.db.add(row)
        row.preset = preset
        row.host = host
        row.port = port
        row.security = security
        row.address = address
        row.username = username
        row.sender_name = sender
        row.is_active = True
        if not password and not keep:
            row.password_sealed = None
            row.password_length = None
        if password:
            row.password_sealed = seal(password, self.settings.resolved_secret_key())
            row.password_length = len(password)
        self.db.flush()
        return row

    def test(self) -> TestOutcome:
        """Send a test letter to the administrator's own account address: what happened,
        to which address and with which subject (to find it in the mailbox)."""
        ns = get_notify_settings()
        config = config_for(self.db, self.ctx.club_id, ns, self.settings)
        if config is None:
            return TestOutcome("not_configured", "notifications.mail.test.not_configured")
        user = self.db.get(User, self.ctx.actor.user_id)
        if user is None or not user.email:
            return TestOutcome("no_address", "notifications.mail.test.no_address")
        subject = self.test_subject()
        text = get_translator(self.settings.default_locale).gettext("notifications.mail.test.body")
        if ns.is_dry_run(self.settings.env):
            if self.settings.env == "test":
                TEST_OUTBOX.append((user.email, subject, text))
            return TestOutcome(
                "dry_run", "notifications.mail.test.dry_run", None, user.email, subject
            )
        code = mail_errors.from_send_mail(send_mail(config, user.email, subject, text))
        problem = mail_errors.classify(code)
        record(
            self.db,
            "mail_club_test",
            "club_mail",
            self.ctx.club_id,
            changes={
                "result": "error" if problem else "accepted",
                "category": problem.category if problem else None,
            },
            club_id=self.ctx.club_id,
        )
        if problem is None:
            return TestOutcome(
                "accepted", "notifications.mail.test.sent", None, user.email, subject
            )
        return TestOutcome("error", "notifications.mail.test.error", code, user.email, subject)

    def test_subject(self) -> str:
        t = get_translator(self.settings.default_locale)
        club = self.db.get(Club, self.ctx.club_id)
        return t.gettext("notifications.mail.test.subject", club=club.name if club else "")

    def broken_mailboxes(self) -> list[str]:
        """Addresses of the current user's own mailboxes of «Електронна пошта» that cannot
        connect: a passed test letter here says nothing about them. Others' mailboxes stay
        private. Asked through ``core.broken_mailboxes``: empty while mail is off."""
        return broken_mailboxes(self.db, self.ctx.club_id, self.ctx.actor.user_id)


@dataclass(frozen=True)
class TestOutcome:
    """The result of a test letter. ``result``: accepted | dry_run | error |
    not_configured | no_address; ``code``: the stored code of the failure (no server text)."""

    result: str
    key: str
    code: str | None = None
    recipient: str | None = None
    subject: str | None = None

    @property
    def api_result(self) -> str:
        """The value the API has always returned: sent, dry_run, auth, tls, failed, …"""
        if self.result == "accepted":
            return "sent"
        if self.result != "error":
            return self.result
        problem = mail_errors.classify(self.code)
        category = problem.category if problem else "server"
        if category.startswith("auth"):
            return "auth"
        return "tls" if category in ("tls", "cert") else "failed"


def _values(row: ClubMail | None) -> dict[str, Any]:
    if row is None:
        return {"preset": "gmail", "port": 587, "security": "starttls"}
    return {
        "preset": row.preset,
        "host": row.host,
        "port": row.port,
        "security": row.security,
        "address": row.address,
        "username": row.username or "",
        "sender_name": row.sender_name or "",
    }


TEST_COOKIE = "club_mail_attempt"
TEST_TTL = 90


def _test_cipher(ctx: ClubContext, settings: Settings) -> Fernet:
    scope = json.dumps(["club-mail-test-v1", ctx.club_id, ctx.actor.user_id])
    return _fernet(settings.resolved_secret_key(), info=scope.encode())


def _test_card(svc: ClubMailService, request: Request) -> dict[str, Any]:
    """Only the actual POST outcome, including the address and subject at send time."""
    token = request.cookies.get(TEST_COOKIE)
    if not token:
        return {}
    try:
        data = _test_cipher(svc.ctx, svc.settings).decrypt(token.encode(), ttl=TEST_TTL)
    except InvalidToken:
        return {}
    outcome = TestOutcome(**json.loads(data))
    return {
        "result": outcome.result,
        "recipient": outcome.recipient,
        "subject": outcome.subject,
        "problem": mail_errors.classify(outcome.code),
        "broken": svc.broken_mailboxes() if outcome.result in ("accepted", "dry_run") else [],
        "mail_link": ModuleAccess(svc.db, svc.ctx.club_id).is_enabled("mail")
        and PermissionService(svc.db, svc.ctx.actor).can("mail.read"),
    }


def _page(
    page: Page,
    svc: ClubMailService,
    *,
    values: dict[str, Any] | None = None,
    errors: dict[str, str] | None = None,
    status: int = 200,
) -> Response:
    me = svc.db.get(User, svc.ctx.actor.user_id)
    my_email = me.email if me else None
    response = page.render(
        "notifications/club_mail.html",
        status_code=status,
        tab="club_mail",
        v=values or _values(svc.row()),
        errors=errors or {},
        presets=PRESETS,
        securities=SECURITY,
        state=svc.state(),
        my_email=my_email,
        test=_test_card(svc, page.request) if page.request.method == "GET" else {},
    )
    if TEST_COOKIE in page.request.cookies:
        response.delete_cookie(TEST_COOKIE, path=PAGE)
        response.headers["Cache-Control"] = "no-store"
    return response


@web.get(PAGE)
def club_mail_page(
    page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep, _admin: AdminActor
) -> Response:
    return _page(page, ClubMailService(db, ctx, settings))


@web.post(PAGE)
async def club_mail_save(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    _admin: AdminActor,
    _confirmed: Confirmed,
) -> Response:
    form = await request.form()
    values = {k: form.get(k) for k in ("preset", "host", "port", "security", "address")}
    values |= {k: form.get(k) for k in ("username", "sender_name", "password")}
    svc = ClubMailService(db, ctx, settings)
    try:
        svc.save(values)
    except ValidationFailed as e:
        db.rollback()
        values.pop("password", None)
        return _page(page, svc, values=values, errors=e.errors, status=422)
    db.commit()
    return redirect(PAGE, flash=("success", "notifications.mail.saved"))


@web.post(f"{PAGE}/test")
def club_mail_test(
    db: DbSession, ctx: ClubCtx, settings: SettingsDep, _admin: AdminActor
) -> Response:
    outcome = ClubMailService(db, ctx, settings).test()
    db.commit()
    response = redirect(f"{PAGE}#club-mail-test-h")
    token = _test_cipher(ctx, settings).encrypt(json.dumps(asdict(outcome)).encode())
    response.set_cookie(
        TEST_COOKIE,
        token.decode(),
        max_age=TEST_TTL,
        path=PAGE,
        secure=settings.secure_cookies,
        httponly=True,
        samesite="lax",
    )
    return response


# ---- API ----------------------------------------------------------------------------------


class ClubMailIn(BaseModel):
    preset: str = "gmail"
    host: str = Field(default="", max_length=200)
    port: int = 587
    security: str = "starttls"
    address: str = Field(max_length=300)
    username: str | None = Field(default=None, max_length=254)
    sender_name: str | None = Field(default=None, max_length=120)
    # Write-only. Left out or empty: the saved password stays.
    password: str | None = Field(default=None, max_length=256)


class ClubMailOut(BaseModel):
    preset: str | None
    host: str | None
    port: int | None
    security: str | None
    address: str | None
    username: str | None
    sender_name: str | None
    has_password: bool
    from_env: bool
    configured: bool
    dry_run: bool


def _out(svc: ClubMailService) -> ClubMailOut:
    row = svc.row()
    st = svc.state()
    return ClubMailOut(
        preset=row.preset if row else None,
        host=row.host if row else None,
        port=row.port if row else None,
        security=row.security if row else None,
        address=row.address if row else None,
        username=row.username if row else None,
        sender_name=row.sender_name if row else None,
        has_password=st["has_password"],
        from_env=st["from_env"],
        configured=st["configured"],
        dry_run=st["dry_run"],
    )


@api.get("/club-mail", response_model=ClubMailOut)
def api_club_mail(
    db: DbSession, ctx: ClubCtx, settings: SettingsDep, _admin: AdminActor
) -> ClubMailOut:
    return _out(ClubMailService(db, ctx, settings))


@api.put("/club-mail", response_model=ClubMailOut, responses={422: {}})
def api_club_mail_set(
    body: ClubMailIn,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    _admin: AdminActor,
    _confirmed: Confirmed,
) -> Response:
    svc = ClubMailService(db, ctx, settings)
    try:
        svc.save(body.model_dump())
    except ValidationFailed as e:
        db.rollback()
        return JSONResponse({"detail": "validation_error", "errors": e.errors}, 422)
    db.commit()
    return JSONResponse(_out(svc).model_dump())


@api.post("/club-mail/test")
def api_club_mail_test(
    db: DbSession, ctx: ClubCtx, settings: SettingsDep, _admin: AdminActor
) -> dict[str, str | None]:
    outcome = ClubMailService(db, ctx, settings).test()
    db.commit()
    problem = mail_errors.classify(outcome.code)
    return {
        "result": outcome.api_result,
        "recipient": outcome.recipient,
        "subject": outcome.subject,
        "category": problem.category if problem else None,
        "code": outcome.code,
    }
