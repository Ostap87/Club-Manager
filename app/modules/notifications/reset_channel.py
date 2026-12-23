"""The core's password reset link in the Telegram chat a person linked to the account
(``core.reset_channel`` extension point, :mod:`app.core.auth.reset_channels`).

Only a chat confirmed by the person (``/start <one-time code>`` from the notification
settings) counts. The chat id never leaves this module. Dry run (``SCM_NOTIFY_DRY_RUN``,
on by default in ``dev`` / ``test``) writes one line to the log instead of sending.
"""

from __future__ import annotations

import logging
from collections import deque

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import utcnow
from app.modules.notifications.channels import TelegramChannel
from app.modules.notifications.models import Channel, NotificationPref
from app.modules.notifications.settings import get_notify_settings
from app.modules.notifications.telegram import chat_closed

log = logging.getLogger("scm.notifications")

# What a dry run "sent", kept only while SCM_ENV=test: (chat id, text).
TEST_TELEGRAM_OUTBOX: deque[tuple[str, str]] = deque(maxlen=50)


def _chat(session: Session, user_id: str) -> str | None:
    """The account's personal chat. Only a private chat has a positive id: a group or a
    channel (negative id) never gets a reset link, whatever was stored."""
    chat = session.scalar(
        select(NotificationPref.telegram_chat_id).where(NotificationPref.user_id == user_id)
    )
    return chat if chat and chat.isdigit() and int(chat) > 0 else None


class TelegramResetChannel:
    key = "telegram"
    label_key = "notifications.reset.channel.telegram"

    def configured(self, session: Session, settings: Settings, club_id: str) -> bool:
        return get_notify_settings().telegram_configured

    def reaches(self, session: Session, settings: Settings, user_id: str) -> bool:
        return bool(_chat(session, user_id))

    def forget(self, session: Session, user_id: str) -> None:
        for pref in session.scalars(
            select(NotificationPref).where(NotificationPref.user_id == user_id)
        ):
            pref.forget_addresses()

    # «Це не я» (``app.core.auth.reset_channels.LinkedChannel``)
    def linked(self, session: Session, user_id: str) -> str | None:
        return session.scalar(
            select(NotificationPref.telegram_chat_id).where(NotificationPref.user_id == user_id)
        )

    def put_back(self, session: Session, user_id: str, address: str | None) -> bool:
        pref = session.scalar(select(NotificationPref).where(NotificationPref.user_id == user_id))
        if pref is None:
            return address is None
        code = pref.link_code, pref.link_code_expires_at
        pref.forget_telegram()
        pref.link_code, pref.link_code_expires_at = code  # maybe the owner's (stop_linking)
        if address is None:
            return True
        elsewhere = session.scalar(
            select(NotificationPref.id).where(
                NotificationPref.telegram_chat_id == address, NotificationPref.user_id != user_id
            )
        )
        if elsewhere is not None or chat_closed(session, address):
            return False
        pref.telegram_chat_id = address
        pref.telegram_linked_at = utcnow()
        pref.channels = [*(pref.channels or []), Channel.TELEGRAM.value]
        return True

    def stop_linking(self, session: Session, user_id: str) -> None:
        for pref in session.scalars(
            select(NotificationPref).where(NotificationPref.user_id == user_id)
        ):
            pref.link_code = None
            pref.link_code_expires_at = None

    def send(
        self, session: Session, settings: Settings, club_id: str, user_id: str, text: str
    ) -> bool:
        chat_id = _chat(session, user_id)
        if not chat_id:
            return False
        ns = get_notify_settings()
        if ns.is_dry_run(settings.env):
            log.info("Dry run: a Telegram message of the application written to the log")
            if settings.env == "test":
                TEST_TELEGRAM_OUTBOX.append((chat_id, text))
            return True
        return TelegramChannel.from_settings(ns).send_plain(chat_id, text, preview=False)


RESET_CHANNEL = TelegramResetChannel()
