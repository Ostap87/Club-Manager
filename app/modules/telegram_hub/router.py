"""Telegram hub: web pages (conversations, channels and groups, posts, broadcasts, the
team page, admin settings), file downloads, the dashboard widget and the JSON API.
Every route goes through :class:`HubService`; Telegram is called only by the worker
after the commit (:func:`worker.kick`)."""

from __future__ import annotations

import contextlib
import re
from datetime import datetime
from typing import Annotated, Any
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core import filters
from app.core.audit.service import record_download
from app.core.auth.deps import ClubCtx, DbSession, SettingsDep
from app.core.config import Settings
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.i18n import get_translator
from app.core.modules.registry import ModuleAccess
from app.core.rbac.admin_rights import has_admin_right
from app.core.storage import StorageDep
from app.core.tenancy import NotFound
from app.core.web.templating import Page, PageDep, redirect
from app.modules.notifications.settings import get_notify_settings
from app.modules.notifications.telegram import last_successful_poll
from app.modules.telegram_hub import worker
from app.modules.telegram_hub.bot import plain
from app.modules.telegram_hub.models import (
    MediaState,
    PostStatus,
    ScheduleMode,
    TgBroadcast,
    TgChat,
    TgConversation,
    TgMessage,
    TgPost,
    TgRequest,
)
from app.modules.telegram_hub.service import (
    POST_ROLES,
    SELECTIONS,
    TEMPLATES,
    HubService,
    LinkTarget,
    Upload,
    digits,
)
from app.modules.telegram_hub.settings import hub_settings
from app.modules.telegram_hub.updates import pending_chats

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["telegram"])

TPL = "telegram_hub/"
CONVERSATIONS_PAGE = 500  # conversations the API gives


def _svc(db: Session, ctx: ClubContext, settings: Settings) -> HubService:
    svc = HubService(db, ctx, settings, get_translator(settings.default_locale))
    svc.require_module()
    return svc


def _qs(**params: Any) -> str:
    clean = {k: v for k, v in params.items() if v not in (None, "", False)}
    return ("?" + urlencode(clean)) if clean else ""


def _render(
    page: Page, svc: HubService, name: str, status_code: int = 200, **extra: Any
) -> HTMLResponse:
    extra.setdefault("qs", _qs)
    extra.setdefault("hub", hub_settings())
    extra.setdefault("plain", plain)
    extra.setdefault("hub_admin", svc.is_admin)
    extra.setdefault("hub_write", svc.can_write)
    extra.setdefault("bot_configured", bool(get_notify_settings().token))
    extra.setdefault("dry_run", get_notify_settings().is_dry_run(svc.settings.env))
    return page.render(TPL + name, status_code=status_code, **extra)


def _form_values(form: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in form:
        if key == "csrf_token":
            continue
        values = [v for v in form.getlist(key) if isinstance(v, str)]
        out[key] = (
            values
            if len(values) > 1 or key.endswith("_ids") or key == "post_roles"
            else (values[0] if values else "")
        )
    return out


async def _upload(form: Any) -> Upload | None:
    file = form.get("file")
    if not isinstance(file, UploadFile) and not hasattr(file, "read"):
        return None
    if not getattr(file, "filename", ""):
        return None
    limit = hub_settings().max_upload_mb * 1024 * 1024
    data = await file.read(limit + 1)
    return Upload(file.filename or "file", file.content_type or "", data)


def _file_response(data: bytes, filename: str) -> Response:
    ascii_name = re.sub(r"[^\w.\-]+", "_", filename, flags=re.ASCII).strip("_") or "file"
    return Response(
        data,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{ascii_name}"; '
            f"filename*=UTF-8''{quote(filename)}",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


# ---- conversations -------------------------------------------------------------------


@web.get("/telegram")
def conversations_page(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    c: Annotated[str, Query()] = "",
) -> Response:
    svc = _svc(db, ctx, settings)
    t = page.t
    unread = (filters.Option("true", t.gettext("telegram_hub.filter.unread")),)
    unlinked = (filters.Option("no", t.gettext("telegram_hub.unlinked")),)
    fields = [
        filters.Field(
            "unread", t.gettext("telegram_hub.filter.messages"), "multi", unread, filters.QUICK
        )
    ]
    if svc.sees_unlinked():
        fields.append(
            filters.Field(
                "linked", t.gettext("telegram_hub.filter.person"), "multi", unlinked, filters.QUICK
            )
        )
    # The open conversation stays while the list beside it is searched.
    bar = filters.FilterBar(
        "tg-conversations",
        "/telegram",
        fields,
        filters.multi_params(page.request.query_params.multi_items()),
        t,
        t.gettext("telegram_hub.search"),
        keep=[("c", c)],
    )
    pager = bar.paginate(
        svc.found(bar.q, unread=bool(bar.many("unread")), unlinked=bool(bar.many("linked")))
    )
    convs = svc.conversations(pager.rows)
    current = svc.conversation(c) if c else None
    extra: dict[str, Any] = {}
    if current is not None:
        if current.unread:
            svc.mark_read(current)
            db.commit()
        messages = svc.messages(current)
        extra = {
            "messages": messages,
            "target": svc.link_target(current),
            "authors": svc.user_names(m.author_user_id for m in messages),
        }
    return _render(
        page,
        svc,
        "conversations.html",
        section="conversations",
        convs=convs,
        labels=svc.labels(convs),
        current=current,
        bar=bar,
        pager=pager,
        **extra,
    )


@web.post("/telegram/conversations/{conv_id}/reply")
async def conversation_reply(
    conv_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
) -> Response:
    svc = _svc(db, ctx, settings)
    conv = svc.conversation(conv_id)
    form = await request.form()
    try:
        svc.reply(conv, _form_values(form))
    except ValidationFailed:
        db.rollback()
        return redirect(
            f"/telegram{_qs(c=conv.id)}", flash=("error", "telegram_hub.flash.text_required")
        )
    db.commit()
    worker.kick()
    return redirect(f"/telegram{_qs(c=conv.id)}", flash=("success", "telegram_hub.flash.queued"))


@web.post("/telegram/conversations/{conv_id}/link")
async def conversation_link(
    conv_id: str, request: Request, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    conv = svc.conversation(conv_id)
    raw = _form_values(await request.form())
    person = str(raw.get("person") or "")
    if ":" in person:
        raw["entity_type"], raw["entity_id"] = person.split(":", 1)
    try:
        svc.link(conv, raw)
    except ValidationFailed:
        db.rollback()
        return redirect(f"/telegram{_qs(c=conv.id)}", flash=("error", "telegram_hub.flash.person"))
    db.commit()
    return redirect(f"/telegram{_qs(c=conv.id)}", flash=("success", "telegram_hub.flash.linked"))


@web.post("/telegram/conversations/{conv_id}/unlink")
def conversation_unlink(
    conv_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    conv = svc.conversation(conv_id)
    svc.unlink(conv)
    db.commit()
    return redirect("/telegram", flash=("success", "telegram_hub.flash.unlinked"))


@web.get("/telegram/people")
def people_options(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    q: Annotated[str, Query(max_length=100)] = "",
) -> Response:
    svc = _svc(db, ctx, settings)
    return _render(page, svc, "_people.html", options=svc.person_options(q))


@web.post("/telegram/link-codes")
async def link_code_page(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    raw = _form_values(await request.form())
    code = svc.link_code(str(raw.get("entity_type") or ""), str(raw.get("entity_id") or ""))
    db.commit()
    username = get_notify_settings().telegram_bot_username
    return _render(
        page,
        svc,
        "link_code.html",
        section="conversations",
        code=code,
        deep_link=f"https://t.me/{username}?start={code.code}" if username else None,
        back=str(raw.get("back") or "/telegram"),
    )


@web.get("/telegram/messages/{message_id}/file")
def message_file(
    message_id: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    storage: StorageDep,
) -> Response:
    svc = _svc(db, ctx, settings)
    msg = svc.message(message_id)
    if msg.media_state != MediaState.STORED.value or not msg.media_key:
        raise NotFound(f"File of {message_id}")
    data = storage.get(msg.media_key)
    if data is None:
        raise NotFound(f"File of {message_id}")
    response = _file_response(data, msg.media_name or "file")
    if msg.conversation_id is not None:
        return record_download(db, request, response, "tg_conversation", msg.conversation_id)
    return record_download(db, request, response, "tg_chat", msg.chat_ref_id)


@web.post("/telegram/messages/{message_id}/retry")
def message_retry(message_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    svc = _svc(db, ctx, settings)
    msg = svc.message(message_id)
    svc.retry_message(msg)
    db.commit()
    worker.kick()
    return redirect(
        f"/telegram{_qs(c=msg.conversation_id)}", flash=("success", "telegram_hub.flash.queued")
    )


# ---- chats ---------------------------------------------------------------------------


@web.get("/telegram/chats")
def chats_page(page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    svc = _svc(db, ctx, settings)
    chats = svc.chats()
    return _render(
        page,
        svc,
        "chats.html",
        section="chats",
        chats=chats,
        pending=[c for c in chats if c.status == "pending"],
        open_requests=svc.open_requests(),
        values={},
        errors={},
    )


@web.post("/telegram/chats")
async def chat_add(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    raw = _form_values(await request.form())
    try:
        chat = svc.add_chat(raw)
    except ValidationFailed as e:
        db.rollback()
        chats = svc.chats()
        return _render(
            page,
            svc,
            "chats.html",
            422,
            section="chats",
            chats=chats,
            pending=[c for c in chats if c.status == "pending"],
            open_requests=svc.open_requests(),
            values=raw,
            errors=e.errors,
        )
    db.commit()
    worker.kick()
    return redirect(
        f"/telegram/chats/{chat.id}", flash=("success", "telegram_hub.flash.chat_added")
    )


def _chat_page(
    page: Page, svc: HubService, chat: TgChat, status: int = 200, **extra: Any
) -> HTMLResponse:
    posts = svc.posts(chat, limit=50)
    return _render(
        page,
        svc,
        "chat.html",
        status,
        section="chats",
        chat=chat,
        posts=posts,
        authors=svc.user_names(p.author_user_id for p in posts),
        teams=svc.teams() if svc.is_admin else [],
        team=next((t for t in svc.teams() if t.id == chat.team_id), None),
        users=svc.club_users() if svc.is_admin else [],
        roles=POST_ROLES,
        can_post=svc.may_post(chat),
        group_messages=_group_messages(svc, chat),
        requests=svc.requests(chat),
        schedule_modes=[m.value for m in ScheduleMode],
        bot_username=get_notify_settings().telegram_bot_username,
        **extra,
    )


def _group_messages(svc: HubService, chat: TgChat) -> list[TgMessage]:
    if not chat.store_messages:
        return []
    from sqlalchemy import select

    return list(
        svc.session.scalars(
            select(TgMessage)
            .where(TgMessage.chat_ref_id == chat.id)
            .order_by(TgMessage.created_at.desc())
            .limit(30)
        )
    )


@web.get("/telegram/chats/{chat_id}")
def chat_page(
    chat_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    return _chat_page(page, svc, svc.chat(chat_id))


@web.post("/telegram/chats/{chat_id}")
async def chat_save(
    chat_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
) -> Response:
    svc = _svc(db, ctx, settings)
    chat = svc.chat(chat_id)
    raw = _form_values(await request.form())
    try:
        svc.update_chat(chat, raw)
    except ValidationFailed as e:
        db.rollback()
        return _chat_page(page, svc, svc.chat(chat_id), 422, errors=e.errors)
    db.commit()
    return redirect(f"/telegram/chats/{chat.id}", flash=("success", "telegram_hub.flash.saved"))


@web.post("/telegram/chats/{chat_id}/{action}")
def chat_action(
    chat_id: str, action: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    chat = svc.chat(chat_id)
    if action == "confirm":
        svc.confirm_chat(chat)
    elif action == "check":
        svc.request_check(chat)
    elif action == "invite":
        svc.request_invite(chat)
    elif action == "remove":
        svc.remove_chat(chat)
        db.commit()
        return redirect("/telegram/chats", flash=("success", "telegram_hub.flash.chat_removed"))
    else:
        raise NotFound(action)
    db.commit()
    worker.kick()
    return redirect(f"/telegram/chats/{chat.id}", flash=("success", f"telegram_hub.flash.{action}"))


@web.post("/telegram/requests/{request_id}/close")
def request_close(request_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    svc = _svc(db, ctx, settings)
    req = svc.request(request_id)
    svc.close_request(req)
    db.commit()
    return redirect(
        f"/telegram/chats/{req.chat_ref_id}", flash=("success", "telegram_hub.flash.request_closed")
    )


# ---- posts ---------------------------------------------------------------------------


@web.get("/telegram/posts")
def posts_page(page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    svc = _svc(db, ctx, settings)
    posts = svc.posts()
    chats = {c.id: c for c in svc.chats(include_removed=True)}
    return _render(
        page,
        svc,
        "posts.html",
        section="posts",
        posts=posts,
        chats=chats,
        authors=svc.user_names(p.author_user_id for p in posts),
    )


def _compose(
    page: Page,
    svc: HubService,
    chat: TgChat | None,
    values: dict[str, Any],
    *,
    errors: dict[str, str] | None = None,
    excluded: list[str] | None = None,
    status: int = 200,
) -> HTMLResponse:
    req = None
    if chat is not None and values.get("request_id"):
        found = svc.request(str(values["request_id"]))
        req = found if found.chat_ref_id == chat.id else None
    return _render(
        page,
        svc,
        "compose.html",
        status,
        section="posts",
        chat=chat,
        req=req,
        chats=[c for c in svc.chats() if svc.may_post(c)],
        values=values,
        errors=errors or {},
        excluded=excluded or [],
        templates=TEMPLATES,
        tournaments=svc.tournaments(),
        teams=svc.teams(),
        photos=svc.consented_athletes(),
    )


@web.get("/telegram/posts/new")
def compose_page(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    chat: Annotated[str, Query()] = "",
    template: Annotated[str, Query()] = "",
    roster: Annotated[str, Query()] = "",
) -> Response:
    svc = _svc(db, ctx, settings)
    svc.require_write()
    target = svc.chat(chat) if chat else None
    values: dict[str, Any] = dict(request.query_params)
    excluded: list[str] = []
    errors: dict[str, str] = {}
    try:
        if roster:
            filled = svc.roster_text(roster)
            values["text"], excluded = filled.text, filled.excluded
        elif template and "fill" in values:
            filled = svc.fill(template, values)
            values["text"], excluded = filled.text, filled.excluded
    except ValidationFailed as e:
        errors = e.errors
    values["excluded"] = len(excluded)
    return _compose(page, svc, target, values, errors=errors, excluded=excluded)


@web.post("/telegram/posts")
async def compose_send(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    storage: StorageDep,
) -> Response:
    svc = _svc(db, ctx, settings)
    form = await request.form()
    raw = _form_values(form)
    chat = svc.chat(str(raw.get("chat_id") or ""))
    try:
        post = svc.create_post(chat, raw, storage, await _upload(form))
    except ValidationFailed as e:
        db.rollback()
        return _compose(page, svc, svc.chat(chat.id), raw, errors=e.errors, status=422)
    db.commit()
    worker.kick()
    key = "scheduled" if post.status == PostStatus.SCHEDULED.value else "queued"
    return redirect(f"/telegram/posts/{post.id}", flash=("success", f"telegram_hub.flash.{key}"))


@web.get("/telegram/posts/{post_id}")
def post_page(
    post_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    post = svc.post(post_id)
    chat = svc.session.get(TgChat, post.chat_ref_id)
    return _render(
        page,
        svc,
        "post.html",
        section="posts",
        post=post,
        chat=chat,
        author=svc.user_names([post.author_user_id]).get(post.author_user_id or "", ""),
        can_edit=chat is not None
        and svc.may_post(chat)
        and (svc.is_admin or post.author_user_id == ctx.actor.user_id)
        and post.status
        in (
            PostStatus.SENT.value,
            PostStatus.SCHEDULED.value,
            PostStatus.QUEUED.value,
            PostStatus.FAILED.value,
        ),
        can_delete=svc.perms.can("telegram.delete")
        and post.status not in (PostStatus.DELETED.value, PostStatus.CANCELLED.value),
        errors={},
    )


@web.post("/telegram/posts/{post_id}")
async def post_edit(
    post_id: str, request: Request, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    post = svc.post(post_id)
    try:
        svc.edit_post(post, _form_values(await request.form()))
    except ValidationFailed:
        db.rollback()
        return redirect(
            f"/telegram/posts/{post_id}", flash=("error", "telegram_hub.flash.not_saved")
        )
    db.commit()
    worker.kick()
    return redirect(f"/telegram/posts/{post_id}", flash=("success", "telegram_hub.flash.edited"))


@web.post("/telegram/posts/{post_id}/delete")
def post_delete(post_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    svc = _svc(db, ctx, settings)
    svc.delete_post(svc.post(post_id))
    db.commit()
    worker.kick()
    return redirect(f"/telegram/posts/{post_id}", flash=("success", "telegram_hub.flash.deleted"))


@web.post("/telegram/posts/{post_id}/retry")
def post_retry(post_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    svc = _svc(db, ctx, settings)
    svc.retry_post(svc.post(post_id))
    db.commit()
    worker.kick()
    return redirect(f"/telegram/posts/{post_id}", flash=("success", "telegram_hub.flash.queued"))


# ---- broadcasts ----------------------------------------------------------------------


@web.get("/telegram/broadcasts")
def broadcasts_page(page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    svc = _svc(db, ctx, settings)
    rows = svc.broadcasts()
    return _render(
        page,
        svc,
        "broadcasts.html",
        section="broadcasts",
        broadcasts=rows,
        authors=svc.user_names(b.author_user_id for b in rows),
    )


@web.get("/telegram/broadcasts/new")
def broadcast_new(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    kind: Annotated[str, Query()] = "",
    ref: Annotated[str, Query()] = "",
    text: Annotated[str, Query(max_length=5000)] = "",
) -> Response:
    svc = _svc(db, ctx, settings)
    svc.require_write()
    preview = None
    errors: dict[str, str] = {}
    if kind and ref:
        try:
            preview = svc.preview(kind, ref)
        except ValidationFailed as e:
            errors = e.errors
    return _render(
        page,
        svc,
        "broadcast_new.html",
        section="broadcasts",
        options=svc.selection_options(),
        kinds=SELECTIONS,
        values={"kind": kind, "ref": ref, "text": text},
        preview=preview,
        errors=errors,
    )


@web.post("/telegram/broadcasts")
async def broadcast_create(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    raw = _form_values(await request.form())
    try:
        b = svc.create_broadcast(raw)
    except ValidationFailed as e:
        db.rollback()
        preview = None
        with contextlib.suppress(ValidationFailed):
            preview = svc.preview(str(raw.get("kind") or ""), str(raw.get("ref") or ""))
        return _render(
            page,
            svc,
            "broadcast_new.html",
            422,
            section="broadcasts",
            options=svc.selection_options(),
            kinds=SELECTIONS,
            values=raw,
            preview=preview,
            errors=e.errors,
        )
    db.commit()
    worker.kick()
    return redirect(
        f"/telegram/broadcasts/{b.id}", flash=("success", "telegram_hub.flash.broadcast")
    )


@web.get("/telegram/broadcasts/{broadcast_id}")
def broadcast_page(
    broadcast_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
) -> Response:
    svc = _svc(db, ctx, settings)
    b = svc.broadcast(broadcast_id)
    name = "_broadcast_progress.html" if page.is_htmx else "broadcast.html"
    return _render(
        page,
        svc,
        name,
        section="broadcasts",
        b=b,
        recipients=svc.recipients(b),
        author=svc.user_names([b.author_user_id]).get(b.author_user_id or "", ""),
    )


@web.post("/telegram/broadcasts/{broadcast_id}/cancel")
def broadcast_cancel(
    broadcast_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    svc.cancel_broadcast(svc.broadcast(broadcast_id))
    db.commit()
    return redirect(
        f"/telegram/broadcasts/{broadcast_id}", flash=("success", "telegram_hub.flash.cancelled")
    )


# ---- team page -----------------------------------------------------------------------


@web.get("/telegram/teams/{team_id}")
def team_page(
    team_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    tsvc = svc.team_service()
    if tsvc is None:
        raise NotFound(f"Team {team_id}")
    team = tsvc.get(team_id)
    chats = [c for c in svc.chats() if c.team_id == team.id]
    return _render(page, svc, "team.html", section="chats", team=team, chats=chats)


# ---- admin settings ------------------------------------------------------------------


@web.get("/admin/telegram")
def admin_page(page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    svc = _svc(db, ctx, settings)
    svc.require_admin()
    chats = svc.chats(include_removed=True)
    return _render(
        page,
        svc,
        "settings.html",
        status=worker.bot_status(db),
        bot_username=get_notify_settings().telegram_bot_username,
        chats=chats,
        names=svc.user_names(u for c in chats for u in (c.post_user_ids or [])),
        users=svc.club_users(),
        unlinked=set(svc.club_settings().unlinked_user_ids or []),
        templates=TEMPLATES,
        template_texts={k: svc.template_text(k) for k in TEMPLATES},
        hub=hub_settings(),
    )


@web.post("/admin/telegram/status")
def admin_status(db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    svc = _svc(db, ctx, settings)
    svc.require_admin()
    worker.request_status(db)
    db.commit()
    worker.kick()
    return redirect("/admin/telegram", flash=("success", "telegram_hub.flash.status_requested"))


@web.post("/admin/telegram/settings")
async def admin_settings(
    request: Request, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    form = await request.form()
    svc.set_unlinked_viewers([str(v) for v in form.getlist("unlinked_user_ids")])
    db.commit()
    return redirect("/admin/telegram", flash=("success", "telegram_hub.flash.saved"))


@web.post("/admin/telegram/templates/{key}")
async def admin_template(
    key: str, request: Request, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    svc = _svc(db, ctx, settings)
    form = await request.form()
    svc.save_template(key, str(form.get("text") or ""))
    db.commit()
    return redirect("/admin/telegram", flash=("success", "telegram_hub.flash.saved"))


# ---- athlete profile section ---------------------------------------------------------


def profile_section(session: Session, ctx: ClubContext, athlete: Any) -> dict[str, Any]:
    """Is the Telegram of the athlete and of their guardian linked to the bot? A bot can
    write only to people who started it, so a phone number alone is not enough."""
    from app.core.config import get_settings

    settings = get_settings()
    svc = HubService(session, ctx, settings, get_translator(settings.default_locale))
    if not svc._module_on("notifications"):
        return {"tg_note": "telegram_hub.profile.off", "tg_rows": []}
    if not svc.can_see_contacts():
        return {"tg_note": "telegram_hub.profile.no_contacts", "tg_rows": []}
    convs = {c.entity_type: c for c in svc.conversations_for_athlete(athlete.id)}
    rows = [{"kind": "athlete", "name": "", "conv": convs.get("athlete")}]
    parent = next((p for p in athlete.parents if p.name or p.phone), None)
    guardian = convs.get("guardian")
    if parent or athlete.emergency_name or athlete.emergency_phone or guardian:
        name = (parent.name if parent else None) or athlete.emergency_name or ""
        # A chat linked by a shared phone: the name of the person with that number.
        tail = digits(guardian.phone) if guardian else ""
        people = [(p.phone, p.name) for p in athlete.parents]
        people.append((athlete.emergency_phone, athlete.emergency_name))
        matched = next((n for phone, n in people if tail and n and digits(phone) == tail), None)
        rows.append({"kind": "guardian", "name": matched or name, "conv": guardian})
    return {"tg_rows": rows, "tg_can_write": svc.can_write, "tg_athlete": athlete}


# ---- widget --------------------------------------------------------------------------


def widget_context(session: Session, ctx: ClubContext) -> dict[str, Any]:
    from app.core.config import get_settings

    if not ModuleAccess(session, ctx.club_id).is_enabled("notifications", ctx.actor.role):
        return {}
    settings = get_settings()
    svc = HubService(session, ctx, settings, get_translator(settings.default_locale))
    convs = svc.conversations(svc.found(unread=True)[:5])
    out = {
        "tg_requests": sum(svc.open_requests().values()),
        "tg_unread": svc.unread_total(),
        "tg_convs": convs,
        "tg_labels": svc.labels(convs),
        "tg_pending": pending_chats(session, ctx.club_id) if svc.is_admin else 0,
    }
    if (
        svc.is_admin
        and has_admin_right(session, ctx.actor, "admin.options")
        and get_notify_settings().telegram_configured
    ):
        out["tg_poll"] = last_successful_poll(session)
    elif not (out["tg_requests"] or out["tg_unread"] or out["tg_pending"]):
        return {}
    return out


# ---- API -----------------------------------------------------------------------------


class ChatOut(BaseModel):
    id: str
    kind: str
    title: str
    username: str | None
    status: str
    can_post: bool
    may_post: bool
    team_id: str | None
    store_messages: bool
    schedule_mode: str = "off"
    allow_requests: bool = False
    post_user_ids: list[str] = Field(default_factory=list)
    post_roles: list[str] = Field(default_factory=list)
    checked_at: datetime | None
    last_error: str | None
    invite_link: str | None = None


def _chat_out(svc: HubService, c: TgChat) -> ChatOut:
    admin = svc.is_admin
    return ChatOut(
        id=c.id,
        kind=c.kind,
        title=c.title,
        username=c.username,
        status=c.status,
        can_post=c.can_post,
        may_post=svc.may_post(c),
        team_id=c.team_id,
        store_messages=c.store_messages,
        schedule_mode=c.schedule_mode,
        allow_requests=c.allow_requests,
        post_user_ids=list(c.post_user_ids or []) if admin else [],
        post_roles=list(c.post_roles or []) if admin else [],
        checked_at=c.checked_at,
        last_error=c.last_error,
        invite_link=c.invite_link,
    )


class ChatIn(BaseModel):
    chat: str = ""
    title: str = ""


class ChatPatch(BaseModel):
    team_id: str | None = None
    post_user_ids: list[str] = Field(default_factory=list)
    post_roles: list[str] = Field(default_factory=list)
    store_messages: bool = False
    schedule_mode: str = "off"
    allow_requests: bool = False


class RequestOut(BaseModel):
    id: str
    chat_id: str
    sender_name: str
    text: str
    status: str
    created_at: datetime
    answered_by: str | None
    answered_at: datetime | None
    post_id: str | None


def _request_out(r: TgRequest) -> RequestOut:
    return RequestOut(
        id=r.id,
        chat_id=r.chat_ref_id,
        sender_name=r.sender_name,
        text=r.text,
        status=r.status,
        created_at=r.created_at,
        answered_by=r.answered_by,
        answered_at=r.answered_at,
        post_id=r.post_id,
    )


@api.get("/telegram/status")
def api_status(db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> dict[str, Any]:
    svc = _svc(db, ctx, settings)
    svc.require_admin()
    s = get_notify_settings()
    return {
        "configured": bool(s.token),
        "dry_run": s.is_dry_run(settings.env),
        "bot_username": s.telegram_bot_username,
        "status": worker.bot_status(db),
    }


@api.post("/telegram/status/check", status_code=202)
def api_status_check(db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> dict[str, str]:
    svc = _svc(db, ctx, settings)
    svc.require_admin()
    worker.request_status(db)
    db.commit()
    worker.kick()
    return {"status": "requested"}


@api.get("/telegram/chats", response_model=list[ChatOut])
def api_chats(db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> list[ChatOut]:
    svc = _svc(db, ctx, settings)
    return [_chat_out(svc, c) for c in svc.chats()]


@api.post("/telegram/chats", response_model=ChatOut, status_code=201)
def api_chat_add(body: ChatIn, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> ChatOut:
    svc = _svc(db, ctx, settings)
    chat = svc.add_chat(body.model_dump())
    db.commit()
    worker.kick()
    return _chat_out(svc, chat)


@api.get("/telegram/chats/{chat_id}", response_model=ChatOut)
def api_chat(chat_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> ChatOut:
    svc = _svc(db, ctx, settings)
    return _chat_out(svc, svc.chat(chat_id))


@api.patch("/telegram/chats/{chat_id}", response_model=ChatOut)
def api_chat_patch(
    chat_id: str, body: ChatPatch, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> ChatOut:
    svc = _svc(db, ctx, settings)
    chat = svc.update_chat(svc.chat(chat_id), body.model_dump())
    db.commit()
    return _chat_out(svc, chat)


@api.get("/telegram/chats/{chat_id}/requests", response_model=list[RequestOut])
def api_requests(
    chat_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> list[RequestOut]:
    svc = _svc(db, ctx, settings)
    return [_request_out(r) for r in svc.requests(svc.chat(chat_id))]


@api.post("/telegram/requests/{request_id}/close", response_model=RequestOut)
def api_request_close(
    request_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> RequestOut:
    svc = _svc(db, ctx, settings)
    req = svc.request(request_id)
    svc.close_request(req)
    db.commit()
    return _request_out(req)


@api.delete("/telegram/chats/{chat_id}", status_code=204)
def api_chat_delete(chat_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    svc = _svc(db, ctx, settings)
    svc.remove_chat(svc.chat(chat_id))
    db.commit()
    return Response(status_code=204)


@api.post("/telegram/chats/{chat_id}/{action}", response_model=ChatOut, status_code=202)
def api_chat_action(
    chat_id: str, action: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> ChatOut:
    svc = _svc(db, ctx, settings)
    chat = svc.chat(chat_id)
    actions = {
        "confirm": svc.confirm_chat,
        "check": svc.request_check,
        "invite": svc.request_invite,
    }
    if action not in actions:
        raise NotFound(action)
    actions[action](chat)
    db.commit()
    worker.kick()
    return _chat_out(svc, chat)


class PostIn(BaseModel):
    chat_id: str
    text: str = ""
    silent: bool = False
    pin: bool = False
    scheduled_at: str | None = None
    template: str | None = None
    athlete_photo: str | None = None
    excluded: int = 0
    request_id: str | None = None  # answer a group member's request (sent as a reply)


class PostOut(BaseModel):
    id: str
    chat_id: str
    author_user_id: str | None
    text: str
    media_kind: str | None
    silent: bool
    pin: bool
    status: str
    pending_action: str
    scheduled_at: datetime | None
    sent_at: datetime | None
    edited_at: datetime | None
    message_id: int | None
    attempts: int
    last_error: str | None
    excluded: int


def _post_out(p: TgPost) -> PostOut:
    return PostOut(
        id=p.id,
        chat_id=p.chat_ref_id,
        author_user_id=p.author_user_id,
        text=p.text,
        media_kind=p.media_kind,
        silent=p.silent,
        pin=p.pin,
        status=p.status,
        pending_action=p.pending_action,
        scheduled_at=p.scheduled_at,
        sent_at=p.sent_at,
        edited_at=p.edited_at,
        message_id=p.message_id,
        attempts=p.attempts,
        last_error=p.last_error,
        excluded=p.excluded,
    )


class TextIn(BaseModel):
    text: str = ""


@api.get("/telegram/posts", response_model=list[PostOut])
def api_posts(
    db: DbSession, ctx: ClubCtx, settings: SettingsDep, chat_id: Annotated[str, Query()] = ""
) -> list[PostOut]:
    svc = _svc(db, ctx, settings)
    chat = svc.chat(chat_id) if chat_id else None
    return [_post_out(p) for p in svc.posts(chat)]


@api.post("/telegram/posts", response_model=PostOut, status_code=201)
def api_post_create(
    body: PostIn, db: DbSession, ctx: ClubCtx, settings: SettingsDep, storage: StorageDep
) -> PostOut:
    svc = _svc(db, ctx, settings)
    post = svc.create_post(svc.chat(body.chat_id), body.model_dump(), storage)
    db.commit()
    worker.kick()
    return _post_out(post)


@api.get("/telegram/posts/{post_id}", response_model=PostOut)
def api_post(post_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> PostOut:
    svc = _svc(db, ctx, settings)
    return _post_out(svc.post(post_id))


@api.patch("/telegram/posts/{post_id}", response_model=PostOut)
def api_post_edit(
    post_id: str, body: TextIn, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> PostOut:
    svc = _svc(db, ctx, settings)
    post = svc.edit_post(svc.post(post_id), body.model_dump())
    db.commit()
    worker.kick()
    return _post_out(post)


@api.delete("/telegram/posts/{post_id}", response_model=PostOut)
def api_post_delete(post_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> PostOut:
    svc = _svc(db, ctx, settings)
    post = svc.delete_post(svc.post(post_id))
    db.commit()
    worker.kick()
    return _post_out(post)


@api.post("/telegram/posts/{post_id}/retry", response_model=PostOut)
def api_post_retry(post_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> PostOut:
    svc = _svc(db, ctx, settings)
    post = svc.post(post_id)
    svc.retry_post(post)
    db.commit()
    worker.kick()
    return _post_out(post)


@api.post("/telegram/templates/{key}/fill")
def api_fill(
    key: str, body: dict[str, Any], db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> dict[str, Any]:
    svc = _svc(db, ctx, settings)
    svc.require_write()
    filled = svc.fill(key, body)
    return {
        "text": filled.text,
        "excluded": len(filled.excluded),
        "excluded_names": filled.excluded,
    }


@api.get("/telegram/teams/{team_id}/roster")
def api_roster(team_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> dict[str, Any]:
    svc = _svc(db, ctx, settings)
    svc.require_write()
    filled = svc.roster_text(team_id)
    return {
        "text": filled.text,
        "excluded": len(filled.excluded),
        "excluded_names": filled.excluded,
    }


class ConversationOut(BaseModel):
    id: str
    name: str
    username: str | None
    entity_type: str | None
    entity_id: str | None
    link_label: str | None
    link_source: str | None
    unread: int
    last_message_at: datetime | None
    last_text: str
    opted_out: bool
    blocked: bool


def _conv_out(c: TgConversation, target: LinkTarget | None) -> ConversationOut:
    return ConversationOut(
        id=c.id,
        name=c.name,
        username=c.username,
        entity_type=target.entity_type if target else None,
        entity_id=target.entity_id if target else None,
        link_label=target.label if target else None,
        link_source=c.link_source if target else None,
        unread=c.unread,
        last_message_at=c.last_message_at,
        last_text=c.last_text,
        opted_out=c.opted_out,
        blocked=c.blocked,
    )


class MessageOut(BaseModel):
    id: str
    direction: str
    created_at: datetime
    sender_name: str
    author_user_id: str | None
    text: str
    media_kind: str | None
    media_name: str | None
    media_state: str
    status: str | None
    last_error: str | None


def _msg_out(m: TgMessage) -> MessageOut:
    return MessageOut(
        id=m.id,
        direction=m.direction,
        created_at=m.created_at,
        sender_name=m.sender_name,
        author_user_id=m.author_user_id,
        text=m.text,
        media_kind=m.media_kind,
        media_name=m.media_name,
        media_state=m.media_state,
        status=m.status,
        last_error=m.last_error,
    )


@api.get("/telegram/conversations", response_model=list[ConversationOut])
def api_conversations(
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
    q: Annotated[str, Query(max_length=100)] = "",
    unread: Annotated[bool, Query()] = False,
) -> list[ConversationOut]:
    svc = _svc(db, ctx, settings)
    convs = svc.conversations(svc.found(q, unread=unread)[:CONVERSATIONS_PAGE])
    targets = svc.targets(convs)
    return [_conv_out(c, targets.get(c.id)) for c in convs]


@api.get("/telegram/conversations/{conv_id}")
def api_conversation(
    conv_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> dict[str, Any]:
    svc = _svc(db, ctx, settings)
    conv = svc.conversation(conv_id)
    return {
        "conversation": _conv_out(conv, svc.link_target(conv)).model_dump(mode="json"),
        "messages": [_msg_out(m).model_dump(mode="json") for m in svc.messages(conv)],
    }


@api.post("/telegram/conversations/{conv_id}/read", response_model=ConversationOut)
def api_conversation_read(
    conv_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> ConversationOut:
    svc = _svc(db, ctx, settings)
    conv = svc.conversation(conv_id)
    svc.mark_read(conv)
    db.commit()
    return _conv_out(conv, svc.link_target(conv))


@api.post("/telegram/conversations/{conv_id}/messages", response_model=MessageOut, status_code=202)
def api_reply(
    conv_id: str, body: TextIn, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> MessageOut:
    svc = _svc(db, ctx, settings)
    msg = svc.reply(svc.conversation(conv_id), body.model_dump())
    db.commit()
    worker.kick()
    return _msg_out(msg)


class LinkIn(BaseModel):
    entity_type: str
    entity_id: str


@api.post("/telegram/conversations/{conv_id}/link", response_model=ConversationOut)
def api_link(
    conv_id: str, body: LinkIn, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> ConversationOut:
    svc = _svc(db, ctx, settings)
    conv = svc.link(svc.conversation(conv_id), body.model_dump())
    db.commit()
    return _conv_out(conv, svc.link_target(conv))


@api.delete("/telegram/conversations/{conv_id}/link", status_code=204)
def api_unlink(conv_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    svc = _svc(db, ctx, settings)
    svc.unlink(svc.conversation(conv_id))
    db.commit()
    return Response(status_code=204)


@api.post("/telegram/link-codes", status_code=201)
def api_link_code(
    body: LinkIn, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> dict[str, Any]:
    svc = _svc(db, ctx, settings)
    code = svc.link_code(body.entity_type, body.entity_id)
    db.commit()
    username = get_notify_settings().telegram_bot_username
    return {
        "code": code.code,
        "command": f"/start {code.code}",
        "link": f"https://t.me/{username}?start={code.code}" if username else None,
        "expires_at": code.expires_at,
    }


class SelectionIn(BaseModel):
    kind: str
    ref: str
    text: str = ""


class BroadcastOut(BaseModel):
    id: str
    status: str
    selection: dict[str, str]
    text: str
    total: int
    without_telegram: int
    sent: int
    failed: int
    created_at: datetime
    finished_at: datetime | None


def _b_out(b: TgBroadcast) -> BroadcastOut:
    return BroadcastOut(
        id=b.id,
        status=b.status,
        selection=dict(b.selection or {}),
        text=b.text,
        total=b.total,
        without_telegram=b.without_telegram,
        sent=b.sent,
        failed=b.failed,
        created_at=b.created_at,
        finished_at=b.finished_at,
    )


@api.post("/telegram/broadcasts/preview")
def api_broadcast_preview(
    body: SelectionIn, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> dict[str, Any]:
    svc = _svc(db, ctx, settings)
    svc.require_write()
    pv = svc.preview(body.kind, body.ref)
    return {
        "label": pv.label,
        "recipients": len(pv.recipients),
        "without_telegram": len(pv.without),
        "names": [p.name for p in pv.recipients],
        "without_names": pv.without,
    }


@api.get("/telegram/broadcasts", response_model=list[BroadcastOut])
def api_broadcasts(db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> list[BroadcastOut]:
    svc = _svc(db, ctx, settings)
    return [_b_out(b) for b in svc.broadcasts()]


@api.post("/telegram/broadcasts", response_model=BroadcastOut, status_code=201)
def api_broadcast_create(
    body: SelectionIn, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> BroadcastOut:
    svc = _svc(db, ctx, settings)
    b = svc.create_broadcast(body.model_dump())
    db.commit()
    worker.kick()
    return _b_out(b)


@api.get("/telegram/broadcasts/{broadcast_id}")
def api_broadcast(
    broadcast_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> dict[str, Any]:
    svc = _svc(db, ctx, settings)
    b = svc.broadcast(broadcast_id)
    return {
        "broadcast": _b_out(b).model_dump(mode="json"),
        "recipients": [
            {"name": r.name, "status": r.status, "last_error": r.last_error, "sent_at": r.sent_at}
            for r in svc.recipients(b)
        ],
    }


@api.post("/telegram/broadcasts/{broadcast_id}/cancel", response_model=BroadcastOut)
def api_broadcast_cancel(
    broadcast_id: str, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> BroadcastOut:
    svc = _svc(db, ctx, settings)
    b = svc.broadcast(broadcast_id)
    svc.cancel_broadcast(b)
    db.commit()
    return _b_out(b)


@api.get("/telegram/unread")
def api_unread(db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> dict[str, int]:
    svc = _svc(db, ctx, settings)
    return {"count": svc.unread_total()}
