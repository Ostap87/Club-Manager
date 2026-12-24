"""Telegram on «Потребує уваги» (``app/core/attention.py``): people nobody has answered
for longer than the club allows, and what the bot could not publish or send. Each viewer
gets the conversations and chats they see on the pages of the module; the state of the
bot and of the chats is for whoever may open its settings."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import timedelta

from sqlalchemy import Subquery, func, or_, select

from app.core.attention import (
    DANGER,
    DEFAULT_ACTION,
    FAILURES_SHOWN,
    AttentionItem,
    AttentionQuery,
    AttentionSource,
)
from app.core.db import utcnow
from app.core.modules.registry import ModuleAccess
from app.core.rbac.admin_rights import has_admin_right
from app.core.storage import storage_settings
from app.modules.athletes.models import Athlete
from app.modules.telegram_hub.models import (
    ChatStatus,
    Direction,
    EntityType,
    PostStatus,
    RequestStatus,
    TgChat,
    TgConversation,
    TgMessage,
    TgPost,
    TgRequest,
)
from app.modules.telegram_hub.service import RESOURCE, HubService
from app.modules.telegram_hub.worker import bot_down

# Older messages without an answer are history, not somebody waiting.
UNANSWERED_DAYS = 90
SETTINGS = "/admin/telegram"
PEOPLE = (EntityType.ATHLETE.value, EntityType.GUARDIAN.value)


def _service(q: AttentionQuery) -> HubService | None:
    """The hub, or nothing while the module it works through is off."""
    if not ModuleAccess(q.session, q.ctx.club_id).is_enabled("notifications", q.ctx.actor.role):
        return None
    return q.once(
        "telegram_hub.service", lambda: HubService(q.session, q.ctx, storage_settings(), q.t)
    )


def _names(svc: HubService, convs: Sequence[TgConversation]) -> dict[str, str]:
    """Whose conversation it is: the athlete it is linked to, else the Telegram name. The
    athletes are read at once, so naming them costs no query each."""
    linked = [c for c in convs if c.entity_type in PEOPLE and c.entity_id]
    ids = {c.entity_id for c in linked}
    held = list(svc.session.scalars(select(Athlete).where(Athlete.id.in_(ids)))) if ids else []
    names = {c.id: c.name or (f"@{c.username}" if c.username else "") for c in convs}
    if held:
        names |= svc.labels(linked)
    return names


def unanswered(q: AttentionQuery) -> Iterator[AttentionItem]:
    svc = _service(q)
    if svc is None:
        return
    yield from _conversations(q, svc)
    yield from _requests(q, svc)


def _answer(q: AttentionQuery) -> str:
    """The button promises an answer only to whoever may write one."""
    return "telegram_hub.attention.answer" if q.perms.can(f"{RESOURCE}.update") else DEFAULT_ACTION


def _answers(svc: HubService) -> Subquery:
    """The last message that did go out, for each conversation. An older one than the
    window cannot be later than a message inside it, so the history is not read."""
    return (
        select(TgMessage.conversation_id, func.max(TgMessage.created_at).label("at"))
        .where(
            TgMessage.club_id == svc.club_id,
            TgMessage.conversation_id.is_not(None),
            TgMessage.direction == Direction.OUT.value,
            TgMessage.created_at >= utcnow() - timedelta(days=UNANSWERED_DAYS),
            # A reply that did not go out is no answer.
            TgMessage.status.not_in((PostStatus.ERROR.value, PostStatus.CANCELLED.value)),
        )
        .group_by(TgMessage.conversation_id)
        .subquery()
    )


def _conversations(q: AttentionQuery, svc: HubService) -> Iterator[AttentionItem]:
    answers = _answers(svc)
    first, last = func.min(TgMessage.created_at), func.max(TgMessage.created_at)
    waits = (
        select(TgMessage.conversation_id, first.label("first"), last.label("last"))
        .outerjoin(answers, answers.c.conversation_id == TgMessage.conversation_id)
        .where(
            TgMessage.club_id == svc.club_id,
            TgMessage.conversation_id.is_not(None),
            TgMessage.direction == Direction.IN.value,
            TgMessage.created_at >= utcnow() - timedelta(days=UNANSWERED_DAYS),
            or_(answers.c.at.is_(None), TgMessage.created_at > answers.c.at),
            # A shared contact or a sticker is kept without words: nothing to answer.
            or_(TgMessage.text != "", TgMessage.media_kind.is_not(None)),
        )
        .group_by(TgMessage.conversation_id)
        .having(first < q.unanswered_before)
        .subquery()
    )
    rows = q.session.execute(
        select(TgConversation, waits.c.first, waits.c.last)
        .join(waits, waits.c.conversation_id == TgConversation.id)
        .where(
            TgConversation.club_id == svc.club_id,
            # Who blocked the bot cannot be answered here.
            TgConversation.blocked.is_(False),
            svc._conversation_scope(),
        )
        .order_by(waits.c.first)
    ).all()
    names = _names(svc, [r[0] for r in rows])
    for conv, since, latest in rows:
        yield AttentionItem(
            key=conv.id,
            occurrence="unanswered",
            moment=latest,  # one more message is another matter
            title=q.t.gettext("telegram_hub.attention.message"),
            subject=names[conv.id],
            since=q.day(since),
            href=f"/telegram?c={conv.id}",
            action_key=_answer(q),
        )


def _requests(q: AttentionQuery, svc: HubService) -> Iterator[AttentionItem]:
    chats = {c.id: c for c in svc.chats()}
    if not chats:
        return
    rows = q.session.scalars(
        select(TgRequest)
        .where(
            TgRequest.club_id == svc.club_id,
            TgRequest.chat_ref_id.in_(list(chats)),
            TgRequest.status == RequestStatus.OPEN.value,
            TgRequest.created_at < q.unanswered_before,
        )
        .order_by(TgRequest.created_at)
    )
    for r in rows:
        yield AttentionItem(
            key=r.id,
            occurrence="open",
            title=q.t.gettext("telegram_hub.attention.request"),
            subject=r.sender_name,
            detail=chats[r.chat_ref_id].title,
            since=q.day(r.created_at),
            href=f"/telegram/chats/{r.chat_ref_id}",
            action_key=_answer(q),
        )


def failures(q: AttentionQuery) -> Iterator[AttentionItem]:
    svc = _service(q)
    if svc is None:
        return
    recent = utcnow() - FAILURES_SHOWN
    chats = {c.id: c for c in svc.chats(include_removed=True)}
    posts = q.session.scalars(
        select(TgPost)
        .where(
            TgPost.club_id == svc.club_id,
            TgPost.chat_ref_id.in_(list(chats)),
            TgPost.status == PostStatus.ERROR.value,
            TgPost.updated_at >= recent,
        )
        .order_by(TgPost.created_at)
    )
    for post in posts if chats else ():
        yield AttentionItem(
            key=post.id,
            occurrence=f"error:{post.updated_at.isoformat()}",
            title=q.t.gettext("telegram_hub.attention.post"),
            subject=chats[post.chat_ref_id].title,
            since=q.day(post.created_at),
            tone=DANGER,
            href=f"/telegram/posts/{post.id}",
        )
    answers = _answers(svc)
    rows = q.session.execute(
        select(TgConversation, func.min(TgMessage.created_at), func.max(TgMessage.id))
        .join(TgMessage, TgMessage.conversation_id == TgConversation.id)
        .outerjoin(answers, answers.c.conversation_id == TgConversation.id)
        .where(
            TgConversation.club_id == svc.club_id,
            TgConversation.blocked.is_(False),
            svc._conversation_scope(),
            TgMessage.direction == Direction.OUT.value,
            TgMessage.status == PostStatus.ERROR.value,
            TgMessage.created_at >= recent,
            # Written anew and delivered since: the person has the answer.
            or_(answers.c.at.is_(None), TgMessage.created_at > answers.c.at),
        )
        .group_by(TgConversation.id)
        .order_by(func.min(TgMessage.created_at))
    ).all()
    names = _names(svc, [r[0] for r in rows])
    for conv, since, latest in rows:
        yield AttentionItem(
            key=conv.id,
            # The message and not its time: it may fail long after it was written.
            occurrence=f"error:{latest}",
            title=q.t.gettext("telegram_hub.attention.reply"),
            subject=names[conv.id],
            since=q.day(since),
            tone=DANGER,
            href=f"/telegram?c={conv.id}",
        )
    actor = q.ctx.actor
    if actor.is_admin and has_admin_right(q.session, actor, "admin.options"):
        yield from _setup(q, list(chats.values()))


def bot_trouble(q: AttentionQuery) -> Iterator[AttentionItem]:
    """The bot itself (one for the installation): the posts and chats have names."""
    if bot_down(q.session):
        yield AttentionItem(
            key="bot",
            occurrence="error",
            title=q.t.gettext("telegram_hub.attention.bot"),
            subject=q.t.gettext("telegram_hub.title"),
            tone=DANGER,
            href=SETTINGS,
            action_key="telegram_hub.attention.settings",
            installation=True,
            channel="telegram",
        )


def _setup(q: AttentionQuery, chats: Sequence[TgChat]) -> Iterator[AttentionItem]:
    yield from bot_trouble(q)
    for chat in chats:
        # A short network failure leaves ``can_post`` as it was; the worker asks again.
        if chat.status == ChatStatus.ACTIVE.value and chat.last_error and not chat.can_post:
            yield AttentionItem(
                key=chat.id,
                occurrence="error",
                title=q.t.gettext("telegram_hub.attention.chat"),
                subject=chat.title,
                since=q.day(chat.checked_at) if chat.checked_at else None,
                tone=DANGER,
                href=SETTINGS,
                action_key="telegram_hub.attention.settings",
            )


SOURCES = [
    AttentionSource(
        "telegram_hub.unanswered",
        "telegram_hub.attention.unanswered_title",
        unanswered,
        icon="message",
        order=52,
        permissions=(RESOURCE,),
    ),
    AttentionSource(
        "telegram_hub.failure",
        "telegram_hub.attention.failure_title",
        failures,
        icon="send",
        order=71,
        permissions=(RESOURCE,),
        troubles=bot_trouble,
    ),
]
