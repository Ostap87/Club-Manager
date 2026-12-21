"""Settings -> "Автоматичні листи" (`/admin/club-mail`): the club's outgoing mail,
entered once by an administrator.

The password is write-only: the page and the API say only whether one is saved and how
long it is. With ``SCM_NOTIFY_SMTP_*`` set on the server the page is read-only.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.auth.deps import AdminActor, ClubCtx, DbSession, SettingsDep
from app.core.auth.email import InvalidEmail, normalize_email
from app.core.config import Settings
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.i18n import get_translator
from app.core.models import Club, User
from app.core.web.templating import Page, PageDep, redirect
from app.modules.notifications.models import ClubMail
from app.modules.notifications.outgoing import (
    PRESETS,
    SECURITY,
    TEST_OUTBOX,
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

    def test(self) -> str:
        """Send a test letter to the administrator's own account address. Returns a
        message key: what happened."""
        ns = get_notify_settings()
        config = config_for(self.db, self.ctx.club_id, ns, self.settings)
        if config is None:
            return "notifications.mail.test.not_configured"
        user = self.db.get(User, self.ctx.actor.user_id)
        if user is None or not user.email:
            return "notifications.mail.test.no_address"
        t = get_translator(self.settings.default_locale)
        club = self.db.get(Club, self.ctx.club_id)
        subject = t.gettext("notifications.mail.test.subject", club=club.name if club else "")
        text = t.gettext("notifications.mail.test.body")
        if ns.is_dry_run(self.settings.env):
            if self.settings.env == "test":
                TEST_OUTBOX.append((user.email, subject, text))
            return "notifications.mail.test.dry_run"
        error = send_mail(config, user.email, subject, text)
        if error is None:
            return "notifications.mail.test.sent"
        if error.startswith("auth"):
            return "notifications.mail.test.auth"
        if error == "tls":
            return "notifications.mail.test.tls"
        return "notifications.mail.test.failed"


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


def _page(
    page: Page,
    svc: ClubMailService,
    *,
    values: dict[str, Any] | None = None,
    errors: dict[str, str] | None = None,
    status: int = 200,
) -> Response:
    me = svc.db.get(User, svc.ctx.actor.user_id)
    return page.render(
        "notifications/club_mail.html",
        status_code=status,
        tab="club_mail",
        v=values or _values(svc.row()),
        errors=errors or {},
        presets=PRESETS,
        securities=SECURITY,
        state=svc.state(),
        my_email=me.email if me else None,
    )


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
    key = ClubMailService(db, ctx, settings).test()
    level = "success" if key.endswith((".sent", ".dry_run")) else "error"
    return redirect(PAGE, flash=(level, key))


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
    body: ClubMailIn, db: DbSession, ctx: ClubCtx, settings: SettingsDep, _admin: AdminActor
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
) -> dict[str, str]:
    key = ClubMailService(db, ctx, settings).test()
    return {"result": key.rsplit(".", 1)[-1]}
