"""The hub's background work: checks of chats and of the bot, invite links, scheduled and
queued posts (edits, deletions, pins), replies in conversations, broadcasts and downloads
of incoming files. Run by the job ``telegram_hub.send`` every minute and, after a web
action, once in a background thread (:func:`kick`).

Rate limits: :class:`~app.modules.telegram_hub.bot.RateLimiter` keeps below ~30
messages/s overall and ~20/min per group; a group that is at its limit is left for the
next run, and a 429 answer pauses all sending for ``retry_after`` seconds and moves the
item's next attempt accordingly. Temporary errors (no connection, 5xx, no token) retry
with backoff; permanent ones (400/403: chat not found, bot blocked) stop.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from app.core.db import get_db, utcnow
from app.core.storage import current_storage, new_key, put_for_row
from app.modules.telegram_hub.bot import (
    BotApi,
    BotError,
    NotConfigured,
    limiter,
    make_bot,
    storage_ext,
)
from app.modules.telegram_hub.models import (
    BroadcastStatus,
    ChatStatus,
    Direction,
    MediaState,
    PendingAction,
    PostStatus,
    RecipientStatus,
    TgBroadcast,
    TgBroadcastRecipient,
    TgChat,
    TgConversation,
    TgMessage,
    TgPost,
    TgState,
)
from app.modules.telegram_hub.settings import hub_settings
from app.modules.telegram_hub.updates import module_on

log = logging.getLogger("scm.telegram_hub")

BACKOFF_MINUTES = (1, 2, 5, 15, 30, 60, 120)
STATUS_KEY = "bot_status"
STATUS_REQUEST_KEY = "bot_status_requested"
MEDIA_PER_RUN = 20
SENDING = "sending"
# A row left in "sending" this long was interrupted (restart, crash).
STALE_SENDING = timedelta(minutes=10)
UNCONFIRMED = "telegram_hub.error.unconfirmed"
INTERNAL = "telegram_hub.error.internal"
NOT_SET = "telegram_hub.error.no_token"
# How often the bot, and a chat that gave an error, are asked again without a request.
RECHECK_AFTER = timedelta(minutes=15)
# A post this late is not sent by itself (as a broadcast, ``app/modules/broadcast``).
LATE = timedelta(hours=24)
# No connection for this long is a failure somebody should know about.
DOWN_AFTER = timedelta(hours=1)


# Tests replace the launcher (run inline or collect) instead of starting threads.
launcher: Callable[[Callable[[], None]], None] | None = None
_lock = threading.Lock()


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def backoff(attempts: int) -> timedelta:
    return timedelta(minutes=BACKOFF_MINUTES[min(max(attempts, 1), len(BACKOFF_MINUTES)) - 1])


def _short(e: BotError) -> str:
    if isinstance(e, NotConfigured):
        return NOT_SET
    return e.message[:200]


class _Fail:
    """How an item reacts to a failed call: status, next attempt, error text."""

    def __init__(
        self, e: BotError, attempts: int, now: datetime, *, idempotent: bool = False
    ) -> None:
        max_attempts = hub_settings().max_attempts
        self.error = _short(e)
        if e.unconfirmed and not idempotent:
            # It may have been delivered: a person decides whether to send it again.
            self.permanent = True
            self.next: datetime | None = None
            self.error = UNCONFIRMED
        elif e.retry_after is not None:
            self.permanent = False
            self.next = now + timedelta(seconds=e.retry_after + 1)
        elif e.permanent or attempts >= max_attempts:
            self.permanent = True
            self.next = None
        else:
            self.permanent = False
            self.next = now + (
                timedelta(minutes=10) if isinstance(e, NotConfigured) else backoff(attempts)
            )


# ---- entry points ---------------------------------------------------------------------


def launch(fn: Callable[[], None]) -> None:
    if launcher is not None:
        launcher(fn)
        return
    threading.Thread(target=fn, name="scm-telegram-worker", daemon=True).start()


def kick() -> None:
    """Do the pending work soon, in the background (called after a commit)."""
    launch(work_now)


def work_now() -> None:
    if not _lock.acquire(blocking=False):
        return  # a run is in progress; it picks the new work up
    session = get_db().session()
    try:
        process(session)
    except Exception as e:  # a background thread must never die loudly with data
        log.error("Telegram worker failed: %s", type(e).__name__)
        session.rollback()
    finally:
        session.close()
        _lock.release()


def job(session: Session) -> None:
    with _lock:
        process(session)


def process(
    session: Session, bot: BotApi | None = None, now: datetime | None = None
) -> dict[str, int]:
    bot = bot or make_bot()
    now = now or utcnow()
    stats = {"posts": 0, "replies": 0, "broadcast": 0, "media": 0, "errors": 0}
    clubs: dict[str, bool] = {}

    def on(club_id: str) -> bool:
        if club_id not in clubs:
            clubs[club_id] = module_on(session, club_id)
        return clubs[club_id]

    _recover(session, now)
    _bot_status(session, bot, now)
    _chat_checks(session, bot, now, on)
    _posts(session, bot, now, on, stats)
    _replies(session, bot, now, on, stats)
    _broadcasts(session, bot, now, on, stats)
    _media(session, bot, on, stats)
    return stats


def _claim(session: Session, model: Any, row_id: str, now: datetime) -> bool:
    """Take a queued / failed row for sending, atomically: another worker process (the
    scheduled job and a kicked thread in a different process) may want the same row."""
    taken = session.execute(
        update(model)
        .where(model.id == row_id, model.status.in_(("queued", "failed")))
        .values(status=SENDING, next_attempt_at=now)
    ).rowcount  # type: ignore[attr-defined]
    session.commit()
    return bool(taken)


def _recover(session: Session, now: datetime) -> None:
    """Rows left in "sending" by an interrupted run may or may not have gone out: show
    them as an error with "retry" instead of sending them twice."""
    limit = now - STALE_SENDING
    for model in (TgPost, TgMessage, TgBroadcastRecipient):
        session.execute(
            update(model)
            .where(model.status == SENDING, model.next_attempt_at < limit)
            .values(status="error", last_error=UNCONFIRMED, next_attempt_at=None)
        )
    session.commit()


# ---- bot and chat checks --------------------------------------------------------------


def request_status(session: Session) -> None:
    _set(session, STATUS_REQUEST_KEY, "1")


def bot_status(session: Session) -> dict[str, Any]:
    row = session.get(TgState, STATUS_KEY)
    try:
        return dict(json.loads(row.value)) if row and row.value else {}
    except ValueError:
        return {}


def _set(session: Session, key: str, value: str) -> None:
    row = session.get(TgState, key)
    if row is None:
        session.add(TgState(key=key, value=value))
    else:
        row.value = value


def _moment(value: Any) -> datetime | None:
    try:
        return _aware(datetime.fromisoformat(value)) if value else None
    except (TypeError, ValueError):
        return None


def bot_down(session: Session) -> bool:
    """The bot does not work and somebody must act: Telegram refuses the token, or there
    has been no connection for a while. A bot without a token is not set up, not broken."""
    status = bot_status(session)
    if status.get("ok") is not False or status.get("error") == NOT_SET:
        return False
    since = _moment(status.get("failing_since"))
    return bool(status.get("permanent")) or (since is not None and utcnow() - since > DOWN_AFTER)


def _bot_status(session: Session, bot: BotApi, now: datetime) -> None:
    req = session.get(TgState, STATUS_REQUEST_KEY)
    before = bot_status(session)
    if req is None or req.value != "1":
        # By itself from time to time, so that the state is today's and not that of the
        # last time somebody pressed the button.
        if not bot.configured and before.get("ok") is False:
            _set(session, STATUS_KEY, "")  # the refused token was taken away
            session.commit()
            return
        checked = _moment(before.get("checked_at"))
        fresh = checked is not None and timedelta(0) <= now - checked < RECHECK_AFTER
        if bot.dry_run or not bot.configured or fresh:
            return
    status: dict[str, Any] = {"checked_at": now.isoformat(), "dry_run": bot.dry_run}
    try:
        me = bot.get_me()
        status.update(ok=True, username=me.get("username"), id=me.get("id"))
        status["webhook"] = bool(bot.webhook_url())
    except BotError as e:
        status.update(
            ok=False, error=_short(e), permanent=e.permanent or e.message.startswith("401")
        )
        status["failing_since"] = before.get("failing_since") or now.isoformat()
    _set(session, STATUS_KEY, json.dumps(status))
    if req is not None:
        req.value = ""
    session.commit()


def _bot_id(bot: BotApi) -> int | None:
    try:
        return int(bot.get_me().get("id") or 0) or None
    except BotError:
        return None


def _chat_checks(session: Session, bot: BotApi, now: datetime, on: Callable[[str], bool]) -> None:
    wanted = [TgChat.check_requested.is_(True), TgChat.invite_requested.is_(True)]
    again = and_(
        TgChat.status == ChatStatus.ACTIVE.value,
        TgChat.last_error.is_not(None),
        TgChat.can_post.is_(False),  # not a failed invite link: that one is to be read
        or_(
            TgChat.checked_at.is_(None),
            TgChat.checked_at < now - RECHECK_AFTER,
            TgChat.checked_at > now,  # the clock was ahead
        ),
    )
    if bot.configured and not bot.dry_run:
        wanted.append(again)  # an old error must not outlive its cause
    chats = [
        c
        for c in session.scalars(select(TgChat).where(TgChat.deleted_at.is_(None), or_(*wanted)))
        if on(c.club_id)
    ]
    if not chats:
        return
    bot_id = None if bot.dry_run else _bot_id(bot)
    for chat in chats:
        chat_id = chat.id
        try:
            if chat.check_requested or not chat.invite_requested:
                chat = _check_chat(session, chat, bot, bot_id, now)
                chat.check_requested = False
            if chat.invite_requested:
                try:
                    chat.invite_link = bot.invite_link(chat.chat_id, chat.title or "SCM")
                    chat.last_error = None
                except BotError as e:
                    chat.last_error = _short(e)
                chat.invite_requested = False
            session.commit()
        except Exception as e:  # one chat must never stop all sending
            session.rollback()
            log.error("Telegram chat check failed: %s", type(e).__name__)
            session.execute(
                update(TgChat)
                .where(TgChat.id == chat_id)
                .values(
                    check_requested=False,
                    invite_requested=False,
                    last_error=INTERNAL,
                    checked_at=now,
                )
            )
            session.commit()


def _check_chat(
    session: Session, chat: TgChat, bot: BotApi, bot_id: int | None, now: datetime
) -> TgChat:
    """Refresh a chat from Telegram. Returns the row to keep: a chat registered by
    ``@name`` may turn out to be one the club already has under its numeric id."""
    chat.checked_at = now
    if bot.dry_run:
        chat.can_post = True
        chat.last_error = None
        return chat
    try:
        info = bot.get_chat(chat.chat_id)
        real_id = str(info.get("id") or chat.chat_id)  # @username -> numeric id
        if real_id != chat.chat_id:
            others = list(
                session.scalars(
                    select(TgChat).where(TgChat.chat_id == real_id, TgChat.id != chat.id)
                )
            )
            foreign = [
                o
                for o in others
                if o.club_id != chat.club_id
                and o.deleted_at is None
                and o.status != ChatStatus.REMOVED.value
            ]
            if foreign:
                # One bot serves the whole installation: a chat belongs to the club that
                # registered it first.
                chat.status = ChatStatus.REMOVED.value
                chat.can_post = False
                chat.last_error = "telegram_hub.error.chat_taken"
                return chat
            same = next((o for o in others if o.club_id == chat.club_id), None)
            if same is not None:
                # The club already has this chat (pending, active or removed earlier):
                # keep that row and drop the duplicate.
                session.execute(
                    update(TgPost).where(TgPost.chat_ref_id == chat.id).values(chat_ref_id=same.id)
                )
                same.deleted_at = None
                same.status = ChatStatus.ACTIVE.value
                same.created_by = same.created_by or chat.created_by
                same.checked_at = now
                session.delete(chat)
                session.flush()
                chat = same
            chat.chat_id = real_id
        chat.title = str(info.get("title") or chat.title)[:255]
        chat.username = info.get("username") or chat.username
        if info.get("type") in ("channel", "group", "supergroup"):
            chat.kind = str(info["type"])
        if bot_id is not None:
            from app.modules.telegram_hub.updates import _rights

            member = bot.get_member(chat.chat_id, bot_id)
            chat.bot_status = str(member.get("status") or "")
            chat.can_post, chat.can_pin, chat.can_invite = _rights(chat.kind, member)
        chat.last_error = None
    except BotError as e:
        chat.last_error = _short(e)
        if e.permanent:
            chat.can_post = False
    return chat


# ---- posts ------------------------------------------------------------------------------


def _due(dt: datetime | None, now: datetime) -> bool:
    value = _aware(dt)
    return value is None or value <= now


def _missed(post: TgPost, now: datetime) -> bool:
    """Its time was more than a day ago (the server was off): "tomorrow at 18:00" would come
    after the event. It is not sent by itself; the person may send it again."""
    at = _aware(post.next_attempt_at) or _aware(post.scheduled_at)
    return at is not None and now - at > LATE


def _posts(
    session: Session,
    bot: BotApi,
    now: datetime,
    on: Callable[[str], bool],
    stats: dict[str, int],
) -> None:
    for post in session.scalars(
        select(TgPost).where(TgPost.status == PostStatus.SCHEDULED.value)
    ).all():
        if _due(post.scheduled_at, now):
            post.status = PostStatus.QUEUED.value
            post.next_attempt_at = post.scheduled_at or now
    session.commit()
    rows = session.scalars(
        select(TgPost)
        .where(
            or_(
                TgPost.status.in_((PostStatus.QUEUED.value, PostStatus.FAILED.value)),
                TgPost.pending_action != PendingAction.NONE.value,
            )
        )
        .order_by(TgPost.created_at)
        .limit(hub_settings().batch)
    ).all()
    for post in rows:
        # Fresh state: the post may have been cancelled, edited or taken by another worker
        # since the list was loaded.
        session.refresh(post)
        if (
            post.status not in (PostStatus.QUEUED.value, PostStatus.FAILED.value)
            and post.pending_action == PendingAction.NONE.value
        ):
            continue
        if not _due(post.next_attempt_at, now) or not on(post.club_id):
            continue
        chat = session.get(TgChat, post.chat_ref_id)
        if chat is None or chat.status != ChatStatus.ACTIVE.value:
            if post.pending_action == PendingAction.NONE.value:
                post.status = PostStatus.CANCELLED.value
            post.pending_action = PendingAction.NONE.value
            session.commit()
            continue
        if not bot.dry_run and limiter().group_wait(chat.chat_id) > 0:
            continue  # this chat is at its per-minute limit: next run
        try:
            if post.pending_action == PendingAction.DELETE.value:
                if post.message_id is not None:
                    bot.delete(chat.chat_id, post.message_id)
                post.status = PostStatus.DELETED.value
                post.pending_action = PendingAction.NONE.value
            elif post.pending_action == PendingAction.EDIT.value:
                if post.message_id is not None:
                    bot.edit(
                        chat.chat_id, post.message_id, post.text, caption=bool(post.media_kind)
                    )
                post.edited_at = now
                post.pending_action = PendingAction.NONE.value
                post.last_error = None
            elif _missed(post, now):
                post.status = PostStatus.ERROR.value
                post.last_error = "telegram_hub.error.missed"
            else:
                if not _claim(session, TgPost, post.id, now):
                    continue
                session.refresh(post)
                post.attempts += 1
                session.commit()
                post.message_id = _send_post(bot, chat, post)
                post.status = PostStatus.SENT.value
                post.sent_at = now
                post.last_error = None
                post.next_attempt_at = None
                stats["posts"] += 1
                if post.pin and chat.can_pin:
                    try:
                        bot.pin(chat.chat_id, post.message_id, silent=post.silent)
                    except BotError as e:
                        post.last_error = _short(e)
        except BotError as e:
            stats["errors"] += 1
            fail = _Fail(
                e,
                max(post.attempts, 1),
                now,
                idempotent=post.pending_action != PendingAction.NONE.value,
            )
            post.last_error = fail.error
            if post.pending_action != PendingAction.NONE.value:
                post.next_attempt_at = fail.next
                if fail.permanent:
                    post.pending_action = PendingAction.NONE.value
            else:
                post.status = (PostStatus.ERROR if fail.permanent else PostStatus.FAILED).value
                post.next_attempt_at = fail.next
            log.warning("Telegram post %s failed (attempt %d)", post.id, post.attempts)
        except Exception as e:  # never leave the post in "sending"
            session.rollback()
            stats["errors"] += 1
            log.error("Telegram post failed: %s", type(e).__name__)
            post.status = PostStatus.ERROR.value
            post.pending_action = PendingAction.NONE.value
            post.last_error = INTERNAL
            post.next_attempt_at = None
        session.commit()


def _send_post(bot: BotApi, chat: TgChat, post: TgPost) -> int:
    if post.media_kind and post.media_key:
        data = current_storage().get(post.media_key)
        if data is None:
            raise BotError("telegram_hub.error.file_missing", permanent=True)
        return bot.send_file(
            chat.chat_id,
            post.media_kind,
            data,
            post.media_name or "file",
            post.text,
            silent=post.silent,
            reply_to=post.reply_to_message_id,
        )
    return bot.send_text(
        chat.chat_id, post.text, silent=post.silent, reply_to=post.reply_to_message_id
    )


# ---- replies ----------------------------------------------------------------------------


def _replies(
    session: Session,
    bot: BotApi,
    now: datetime,
    on: Callable[[str], bool],
    stats: dict[str, int],
) -> None:
    rows = session.scalars(
        select(TgMessage)
        .where(
            TgMessage.direction == Direction.OUT.value,
            TgMessage.status.in_((PostStatus.QUEUED.value, PostStatus.FAILED.value)),
        )
        .order_by(TgMessage.created_at)
        .limit(hub_settings().batch)
    ).all()
    for msg in rows:
        if not _due(msg.next_attempt_at, now) or not on(msg.club_id):
            continue
        conv = session.get(TgConversation, msg.conversation_id) if msg.conversation_id else None
        if conv is None:
            msg.status = PostStatus.CANCELLED.value
            session.commit()
            continue
        if not _claim(session, TgMessage, msg.id, now):
            continue
        session.refresh(msg)
        msg.attempts += 1
        session.commit()
        try:
            msg.tg_message_id = bot.send_text(conv.chat_id, msg.text)
            msg.status = PostStatus.SENT.value
            msg.last_error = None
            msg.next_attempt_at = None
            stats["replies"] += 1
        except BotError as e:
            stats["errors"] += 1
            fail = _Fail(e, msg.attempts, now)
            msg.status = (PostStatus.ERROR if fail.permanent else PostStatus.FAILED).value
            msg.last_error = fail.error
            msg.next_attempt_at = fail.next
            if e.permanent and "blocked" in e.message:
                conv.blocked = True
        except Exception as e:  # never leave the reply in "sending"
            session.rollback()
            stats["errors"] += 1
            log.error("Telegram reply failed: %s", type(e).__name__)
            msg.status = PostStatus.ERROR.value
            msg.last_error = INTERNAL
            msg.next_attempt_at = None
        session.commit()


# ---- broadcasts -------------------------------------------------------------------------


def _broadcasts(
    session: Session,
    bot: BotApi,
    now: datetime,
    on: Callable[[str], bool],
    stats: dict[str, int],
) -> None:
    active = session.scalars(
        select(TgBroadcast).where(
            TgBroadcast.status.in_((BroadcastStatus.QUEUED.value, BroadcastStatus.SENDING.value))
        )
    ).all()
    budget = hub_settings().batch
    for b in active:
        if not on(b.club_id):
            continue
        b.status = BroadcastStatus.SENDING.value
        session.commit()  # no write lock while Telegram is being called
        rows = session.scalars(
            select(TgBroadcastRecipient)
            .where(
                TgBroadcastRecipient.broadcast_id == b.id,
                TgBroadcastRecipient.status.in_(
                    (RecipientStatus.QUEUED.value, RecipientStatus.FAILED.value)
                ),
            )
            .order_by(TgBroadcastRecipient.name)
        ).all()
        for r in rows:
            if budget <= 0:
                break
            session.refresh(b)
            if b.status == BroadcastStatus.CANCELLED.value:
                break  # cancelled while this run was sending
            if not _due(r.next_attempt_at, now):
                continue
            if not _claim(session, TgBroadcastRecipient, r.id, now):
                continue  # cancelled, or taken by another worker
            session.refresh(r)
            if _opted_out(session, r):
                r.status = RecipientStatus.SKIPPED.value
                r.next_attempt_at = None
                session.commit()
                continue
            budget -= 1
            r.attempts += 1
            session.commit()
            try:
                bot.send_text(r.chat_id, b.text)
                r.status = RecipientStatus.SENT.value
                r.sent_at = now
                r.last_error = None
                stats["broadcast"] += 1
            except BotError as e:
                stats["errors"] += 1
                fail = _Fail(e, r.attempts, now)
                r.status = (
                    RecipientStatus.ERROR if fail.permanent else RecipientStatus.FAILED
                ).value
                r.last_error = fail.error
                r.next_attempt_at = fail.next
            except Exception as e:  # never leave the recipient in "sending"
                session.rollback()
                stats["errors"] += 1
                log.error("Telegram broadcast send failed: %s", type(e).__name__)
                r.status = RecipientStatus.ERROR.value
                r.last_error = INTERNAL
                r.next_attempt_at = None
            session.commit()
        session.refresh(b)
        _progress(session, b, now)
        session.commit()


def _opted_out(session: Session, r: TgBroadcastRecipient) -> bool:
    if r.conversation_id:
        conv = session.get(TgConversation, r.conversation_id)
        return conv is None or conv.opted_out or conv.blocked
    if r.user_id:
        from app.modules.notifications.models import Channel, NotificationPref

        pref = session.scalar(select(NotificationPref).where(NotificationPref.user_id == r.user_id))
        return (
            pref is None
            or pref.telegram_chat_id != r.chat_id
            or Channel.TELEGRAM.value not in (pref.channels or [])
        )
    return False


def _progress(session: Session, b: TgBroadcast, now: datetime) -> None:
    counts: dict[str, int] = {}
    for (status,) in session.execute(
        select(TgBroadcastRecipient.status).where(TgBroadcastRecipient.broadcast_id == b.id)
    ):
        counts[status] = counts.get(status, 0) + 1
    b.sent = counts.get(RecipientStatus.SENT.value, 0)
    b.failed = counts.get(RecipientStatus.ERROR.value, 0) + counts.get(
        RecipientStatus.FAILED.value, 0
    )
    open_ = (
        counts.get(RecipientStatus.QUEUED.value, 0)
        + counts.get(RecipientStatus.FAILED.value, 0)
        + counts.get(SENDING, 0)
    )
    if open_ == 0 and b.status != BroadcastStatus.CANCELLED.value:
        b.status = BroadcastStatus.DONE.value
        b.finished_at = now


# ---- incoming files ---------------------------------------------------------------------


def _media(session: Session, bot: BotApi, on: Callable[[str], bool], stats: dict[str, int]) -> None:
    if bot.dry_run or not bot.configured:
        return
    rows = session.scalars(
        select(TgMessage)
        .outerjoin(TgConversation, TgConversation.id == TgMessage.conversation_id)
        .where(
            or_(
                TgMessage.media_state == MediaState.PENDING.value,
                and_(
                    TgMessage.media_state == MediaState.WAITING.value,
                    TgConversation.entity_type.is_not(None),
                ),
            )
        )
        .order_by(TgMessage.created_at)
        .limit(MEDIA_PER_RUN)
    ).all()
    max_bytes = hub_settings().max_media_mb * 1024 * 1024
    for msg in rows:
        if not msg.media_file_id:
            msg.media_state = MediaState.ERROR.value  # nothing to download: do not ask again
            session.commit()
            continue
        if not on(msg.club_id):
            continue
        try:
            data = bot.download(msg.media_file_id, max_bytes)
        except BotError as e:
            if e.permanent:
                msg.media_state = (
                    MediaState.TOO_LARGE if e.message == "too_large" else MediaState.ERROR
                ).value
            session.commit()
            continue
        key = new_key(msg.club_id, "telegram", storage_ext(msg.media_name))
        try:
            put_for_row(session, current_storage(), key, data)
        except Exception as e:  # e.g. the disk is full: one file must not block the rest
            log.warning("Could not store a Telegram file: %s", type(e).__name__)
            msg.media_state = MediaState.ERROR.value
            session.commit()
            continue
        msg.media_key = key
        msg.media_size = len(data)
        msg.media_state = MediaState.STORED.value
        stats["media"] += 1
        session.commit()
