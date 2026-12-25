"""The personal cabinet's own notifications: "Сповіщення" (``/my/notifications``) with the
latest notices and the person's settings, and the API under ``/api/v1/my/notifications``.

Only the role ``athlete`` uses these routes; a staff account is sent to its own page
(``/me/notifications``). Closed (404) while the cabinets are off.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.auth.deps import Auth, ClubCtx, DbSession, SettingsDep, client_ip
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.models import Role, User
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.notifications.cabinet import KINDS, cabinets_ready
from app.modules.notifications.models import Channel, NotificationPref
from app.modules.notifications.rules import hidden_kinds
from app.modules.notifications.schemas import LinkIn
from app.modules.notifications.service import InboxService, PrefService
from app.modules.notifications.settings import get_notify_settings

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/my/notifications", tags=["notifications"])

CHANNELS = (Channel.IN_APP.value, Channel.TELEGRAM.value, Channel.EMAIL.value)
SHOWN = 50


def _open(db: DbSession, ctx: ClubCtx) -> None:
    if not cabinets_ready(db, ctx.club_id):
        raise HTTPException(status_code=404)


CABINET = [Depends(_open)]


def _athlete_only(ctx: ClubContext) -> None:
    if ctx.actor.role != Role.ATHLETE:
        raise HTTPException(status_code=404)


class CabinetPrefs:
    """The account's choices: kinds (all on by default) and channels. In the application
    is always on; Telegram needs a linked chat; e-mail needs the account's address."""

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.base = PrefService(session, ctx)

    def get(self) -> NotificationPref:
        pref = self.base.get()
        if pref not in self.session:  # nothing saved yet: the cabinet's defaults
            pref.kinds = list(KINDS)
        return pref

    def ensure(self) -> NotificationPref:
        """The account's row, stored (before a Telegram code is made for it)."""
        pref = self.get()
        if pref not in self.session:
            self.session.add(pref)
            self.session.flush()
        return pref

    def address(self) -> str | None:
        user = self.session.get(User, self.ctx.actor.user_id)
        return user.email if user is not None else None

    def save(self, kinds: list[str] | None, channels: list[str]) -> NotificationPref:
        """Store the choice. ``kinds``: exactly the ticked ones, an empty list means no
        notices at all; None keeps what is stored."""
        pref = self.get()
        if kinds is None:
            kinds = [k for k in (pref.kinds or []) if k in KINDS]
        errors: dict[str, str] = {}
        if any(k not in KINDS for k in kinds):
            errors["kinds"] = "notifications.error.choice"
        if any(c not in CHANNELS for c in channels):
            errors["channels"] = "notifications.error.choice"
        if Channel.TELEGRAM.value in channels and not pref.telegram_chat_id:
            errors["channels"] = "notifications.error.telegram_not_linked"
        if Channel.EMAIL.value in channels and not self.address():
            errors["channels"] = "notifications.my.error.no_address"
        if errors:
            raise ValidationFailed(errors)
        wanted = [k for k in KINDS if k in kinds]
        chosen = [Channel.IN_APP.value] + [
            c for c in CHANNELS if c in channels and c != Channel.IN_APP.value
        ]
        if pref.kinds != wanted:
            pref.kinds = wanted
        if pref.channels != chosen:
            pref.channels = chosen
        if pref not in self.session:
            self.session.add(pref)
        self.session.flush()
        return pref

    def unlink(self) -> NotificationPref:
        """Forget the Telegram chat. The row is stored with the cabinet's defaults first:
        without it the unlinking would create one with the staff's kinds, which lack the
        cabinet's own (the club's answer, announcements, decisions)."""
        self.ensure()
        return self.base.unlink()


def cabinet_unread(session: Session, ctx: ClubContext) -> int:
    """Unread notices of the account (the menu)."""
    if not cabinets_ready(session, ctx.club_id):
        return 0
    return InboxService(session, ctx).unread_count()


def _bot_url(code: str | None) -> str | None:
    username = get_notify_settings().telegram_bot_username
    return f"https://t.me/{username}?start={code}" if username and code else None


def _page(
    page: Any,
    db: Session,
    ctx: ClubContext,
    errors: dict[str, str] | None = None,
    values: dict[str, list[str]] | None = None,
) -> Response:
    prefs = CabinetPrefs(db, ctx)
    pref = prefs.get()
    inbox = InboxService(db, ctx)
    notices = list(inbox.list(limit=SHOWN))
    unread = {n.id for n in notices if n.read_at is None}
    off = hidden_kinds(db, ctx.club_id)
    s = get_notify_settings()
    response = page.render(
        "notifications/my.html",
        status_code=422 if errors else 200,
        notices=notices,
        unread=unread,
        pref=pref,
        # The boxes as stored: with nothing ticked, nothing is ticked.
        v=values or {"kinds": list(pref.kinds or []), "channels": pref.channels or []},
        kinds=[k for k in KINDS if k not in off],
        address=prefs.address(),
        telegram_configured=s.telegram_configured,
        bot_username=s.telegram_bot_username,
        bot_url=_bot_url(pref.link_code),
        quiet=(s.quiet_from, s.quiet_until) if s.quiet_from != s.quiet_until else None,
        daily_cap=s.cabinet_daily_cap,
        errors=errors or {},
    )
    if unread and not errors:
        inbox.mark_all_read()  # they have been shown
        db.commit()
    return response  # type: ignore[no-any-return]


@web.get("/my/notifications", dependencies=CABINET)
def my_page(page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    if ctx.actor.role != Role.ATHLETE:
        return redirect("/me/notifications")
    return _page(page, db, ctx)


@web.post("/my/notifications", dependencies=CABINET)
async def my_save(request: Request, page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    _athlete_only(ctx)
    form = await request.form()
    kinds = [str(k) for k in form.getlist("kinds")]
    channels = [str(c) for c in form.getlist("channels")]
    # What the page did not offer (its module is off) stays as it was.
    stored = CabinetPrefs(db, ctx).get().kinds or []
    off = [k for k in hidden_kinds(db, ctx.club_id) if k in KINDS]
    kinds += [k for k in off if k in stored and k not in kinds]
    try:
        CabinetPrefs(db, ctx).save(kinds, channels)
    except ValidationFailed as exc:
        db.rollback()
        return _page(page, db, ctx, exc.errors, {"kinds": kinds, "channels": channels})
    db.commit()
    return redirect("/my/notifications", flash=("success", "common.saved"))


@web.post("/my/notifications/telegram", dependencies=CABINET)
def my_link(
    page: PageDep,
    request: Request,
    settings: SettingsDep,
    auth: Auth,
    db: DbSession,
    ctx: ClubCtx,
    current_password: Annotated[str, Form(max_length=1024)] = "",
) -> Response:
    _athlete_only(ctx)
    CabinetPrefs(db, ctx).ensure()
    try:
        PrefService(db, ctx).start_link(
            current_password, settings=settings, ip=client_ip(request), session=auth.session
        )
    except ValidationFailed as exc:
        db.rollback()
        return _page(page, db, ctx, exc.errors)
    db.commit()
    return redirect("/my/notifications#telegram")


@web.post("/my/notifications/telegram/unlink", dependencies=CABINET)
def my_unlink(db: DbSession, ctx: ClubCtx) -> Response:
    _athlete_only(ctx)
    CabinetPrefs(db, ctx).unlink()
    db.commit()
    return redirect("/my/notifications", flash=("success", "notifications.flash.unlinked"))


# ---- API ------------------------------------------------------------------------------------


class MyNoticeOut(BaseModel):
    id: str
    kind: str
    title: str
    body: str
    link: str | None
    created_at: datetime
    read: bool


class MySettingsIn(BaseModel):
    # Exactly the wanted kinds ([] = none); left out = keep what is stored.
    kinds: list[str] | None = Field(default=None, max_length=len(KINDS))
    channels: list[str] = Field(default_factory=lambda: [Channel.IN_APP.value], max_length=3)


class MySettingsOut(BaseModel):
    kinds: list[str]
    channels: list[str]
    telegram_linked: bool
    email: str | None


class MyLinkOut(BaseModel):
    code: str
    command: str
    expires_at: datetime
    bot_url: str | None


def _settings_out(prefs: CabinetPrefs, pref: NotificationPref) -> MySettingsOut:
    return MySettingsOut(
        kinds=list(pref.kinds or []),
        channels=list(pref.channels or [Channel.IN_APP.value]),
        telegram_linked=bool(pref.telegram_chat_id),
        email=prefs.address(),
    )


def _unprocessable(exc: ValidationFailed) -> HTTPException:
    return HTTPException(status_code=422, detail={"errors": exc.errors})


@api.get("", response_model=list[MyNoticeOut], dependencies=CABINET)
def api_list(db: DbSession, ctx: ClubCtx, unread: bool = False) -> list[MyNoticeOut]:
    _athlete_only(ctx)
    return [
        MyNoticeOut(
            id=n.id,
            kind=n.kind,
            title=n.title,
            body=n.body,
            link=n.link,
            created_at=n.created_at,
            read=n.read_at is not None,
        )
        for n in InboxService(db, ctx).list(unread_only=unread, limit=SHOWN)
    ]


@api.post("/read-all", dependencies=CABINET)
def api_read_all(db: DbSession, ctx: ClubCtx) -> dict[str, int]:
    _athlete_only(ctx)
    n = InboxService(db, ctx).mark_all_read()
    db.commit()
    return {"count": n}


@api.get("/settings", response_model=MySettingsOut, dependencies=CABINET)
def api_settings(db: DbSession, ctx: ClubCtx) -> MySettingsOut:
    _athlete_only(ctx)
    prefs = CabinetPrefs(db, ctx)
    return _settings_out(prefs, prefs.get())


@api.put("/settings", response_model=MySettingsOut, dependencies=CABINET)
def api_settings_save(body: MySettingsIn, db: DbSession, ctx: ClubCtx) -> MySettingsOut:
    _athlete_only(ctx)
    prefs = CabinetPrefs(db, ctx)
    try:
        pref = prefs.save(body.kinds, body.channels)
    except ValidationFailed as exc:
        db.rollback()
        raise _unprocessable(exc) from exc
    db.commit()
    return _settings_out(prefs, pref)


@api.post("/telegram/link", response_model=MyLinkOut, dependencies=CABINET, responses={400: {}})
def api_link(
    body: LinkIn,
    db: DbSession,
    ctx: ClubCtx,
    request: Request,
    settings: SettingsDep,
    auth: Auth,
) -> MyLinkOut | JSONResponse:
    _athlete_only(ctx)
    CabinetPrefs(db, ctx).ensure()
    try:
        pref = PrefService(db, ctx).start_link(
            body.current_password, settings=settings, ip=client_ip(request), session=auth.session
        )
    except ValidationFailed as exc:
        db.rollback()
        return JSONResponse({"detail": "invalid", "errors": exc.errors}, status_code=400)
    db.commit()
    assert pref.link_code and pref.link_code_expires_at
    return MyLinkOut(
        code=pref.link_code,
        command=f"/start {pref.link_code}",
        expires_at=pref.link_code_expires_at,
        bot_url=_bot_url(pref.link_code),
    )


@api.delete("/telegram/link", response_model=MySettingsOut, dependencies=CABINET)
def api_unlink(db: DbSession, ctx: ClubCtx) -> MySettingsOut:
    _athlete_only(ctx)
    prefs = CabinetPrefs(db, ctx)
    pref = prefs.unlink()
    db.commit()
    return _settings_out(prefs, pref)


__all__ = ["CABINET", "api", "cabinet_unread", "web"]
