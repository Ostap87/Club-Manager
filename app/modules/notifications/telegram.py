"""Telegram bot updates: the single ``getUpdates`` consumer and its extension point.

A bot token allows exactly one ``getUpdates`` consumer, so the notifications module owns
the poll loop (:func:`app.modules.notifications.delivery.telegram_poll`) and hands every
update to the handlers contributed to the extension point ``telegram.update_handler``:

    extensions={TELEGRAM_UPDATE_HANDLER: [UpdateHandler("my_module", handle)]}

Every handler sees every update, in ``order``. A handler that consumed the update (for
example a ``/start CODE`` with its own code) sets ``update.handled = True``; the poll loop
then does not answer "unknown code". Handlers must not raise for bad input; an exception
is logged (type only) and the next handler still runs. Handlers do their own database
work and commit it; network calls other than short replies belong in their own jobs.

Small public API for other modules: :func:`linked_pref` (the user whose notifications are
linked to a Telegram chat) and :func:`bot_username`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.core.i18n import Translator
from app.modules.notifications.channels import TelegramChannel
from app.modules.notifications.models import (
    Channel,
    Delivery,
    DeliveryStatus,
    NotificationPref,
    NotificationState,
)
from app.modules.notifications.settings import get_notify_settings

log = logging.getLogger("scm.notifications")

TELEGRAM_UPDATE_HANDLER = "telegram.update_handler"
# Callables (session, chat id) -> bool: the person has blocked the bot.
TELEGRAM_CHAT_CLOSED = "telegram.chat_closed"
LAST_POLL_KEY = "telegram_last_successful_poll"
BASE_UPDATE_TYPES = ("message", "channel_post")


def last_successful_poll(session: Session) -> datetime | None:
    """Last successful getUpdates request for the installation's shared bot."""
    state = session.get(NotificationState, LAST_POLL_KEY)
    if state is None:
        return None
    try:
        return datetime.fromisoformat(state.value)
    except ValueError:
        return None


@dataclass
class TelegramUpdate:
    """One update from ``getUpdates`` as seen by the handlers."""

    session: Session
    raw: dict[str, Any]
    telegram: TelegramChannel
    now: datetime
    t: Translator
    handled: bool = False
    # Free-form notes handlers leave for each other (e.g. the club a chat belongs to).
    notes: dict[str, Any] = field(default_factory=dict)

    @property
    def update_id(self) -> int:
        return int(self.raw.get("update_id", 0))

    @property
    def message(self) -> dict[str, Any]:
        """The message of any message-like update ({} for other kinds)."""
        for key in ("message", "edited_message", "channel_post", "edited_channel_post"):
            value = self.raw.get(key)
            if isinstance(value, dict):
                return value
        return {}

    @property
    def chat(self) -> dict[str, Any]:
        msg = self.message or self.raw.get("my_chat_member") or {}
        chat = msg.get("chat") if isinstance(msg, dict) else None
        return chat if isinstance(chat, dict) else {}

    @property
    def chat_id(self) -> int | None:
        value = self.chat.get("id")
        return (
            int(value)
            if isinstance(value, int | str) and str(value).lstrip("-").isdigit()
            else None
        )

    @property
    def text(self) -> str:
        return str(self.message.get("text") or "").strip()

    def command(self) -> tuple[str, str] | None:
        """``("/start", "CODE")`` for a bot command (``/start@bot CODE`` too), else None."""
        text = self.text
        if not text.startswith("/"):
            return None
        head, _, arg = text.partition(" ")
        return head.split("@", 1)[0].lower(), arg.strip()


@dataclass(frozen=True)
class UpdateHandler:
    name: str
    handle: Callable[[TelegramUpdate], None]
    # Update kinds the handler needs in addition to "message" and "channel_post"
    # (e.g. "my_chat_member"); the poll loop asks Telegram for the union.
    update_types: tuple[str, ...] = ()
    order: int = 100


def update_handlers() -> list[UpdateHandler]:
    """Handlers of the loaded modules, in order. Without a loaded registry (scripts,
    unit tests) only the notifications handler runs."""
    from app.core.modules.registry import registry
    from app.modules.notifications.delivery import NOTIFICATIONS_HANDLER

    items = [h for _, h in registry.extensions(TELEGRAM_UPDATE_HANDLER)]
    handlers = [h for h in items if isinstance(h, UpdateHandler)] or [NOTIFICATIONS_HANDLER]
    return sorted(handlers, key=lambda h: h.order)


def allowed_updates(handlers: list[UpdateHandler]) -> list[str]:
    kinds = list(BASE_UPDATE_TYPES)
    for h in handlers:
        kinds.extend(k for k in h.update_types if k not in kinds)
    return kinds


def dispatch(update: TelegramUpdate, handlers: list[UpdateHandler]) -> None:
    for handler in handlers:
        try:
            handler.handle(update)
        except Exception as e:  # one handler's bug must not stop the others or the offset
            log.error("Telegram update handler %s failed: %s", handler.name, type(e).__name__)
            update.session.rollback()


def linked_pref(session: Session, chat_id: int | str) -> NotificationPref | None:
    """The user whose notifications are linked to this Telegram chat (private chat id ==
    the Telegram user id), if any."""
    return session.scalar(
        select(NotificationPref).where(NotificationPref.telegram_chat_id == str(chat_id))
    )


def chat_closed(session: Session, chat_id: str) -> bool:
    """Whether, as far as the program knows, the bot cannot write to this chat any more:
    the last message to it was refused for good (the person blocked the bot, the chat is
    gone), or a module that talks to people says so (``TELEGRAM_CHAT_CLOSED``)."""
    from app.core.modules.registry import registry

    last = session.execute(
        select(Delivery.status, Delivery.last_error)
        .where(
            Delivery.channel == Channel.TELEGRAM.value,
            Delivery.recipient == chat_id,
            or_(
                Delivery.status == DeliveryStatus.SENT.value,
                and_(
                    Delivery.status == DeliveryStatus.FAILED.value,
                    Delivery.last_error.like("Telegram 40%"),
                ),
            ),
        )
        .order_by(Delivery.updated_at.desc(), Delivery.id.desc())
        .limit(1)
    ).first()
    if last is not None and last[0] == DeliveryStatus.FAILED.value:
        error = last[1] or ""
        if error.startswith("Telegram 403") or "chat not found" in error:
            return True
    return any(says(session, chat_id) for _, says in registry.extensions(TELEGRAM_CHAT_CLOSED))


def bot_username() -> str | None:
    return get_notify_settings().telegram_bot_username
