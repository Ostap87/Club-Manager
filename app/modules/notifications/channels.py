"""Delivery channels behind one small interface.

Every channel returns a :class:`DeliveryResult` and never raises for delivery problems:
a missing configuration or an unreachable server is a failed delivery with a short reason
(retried later by the dispatch job), never an exception in the caller. Error texts never
contain the bot token, the SMTP password or the message content.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from sqlalchemy.orm import Session

from app.modules.notifications.models import Notification
from app.modules.notifications.outgoing import (
    MAYBE_SENT,
    SmtpConfig,
    SmtpFactory,
    env_config,
    send_mail,
)
from app.modules.notifications.settings import NotifySettings

log = logging.getLogger("scm.notifications")

_MD_SPECIAL = set("_*[]()~`>#+-=|{}.!\\")


def escape_md(text: str) -> str:
    """Escape text for Telegram MarkdownV2 (every special character, see the Bot API)."""
    return "".join("\\" + ch if ch in _MD_SPECIAL else ch for ch in text)


def _escape_md_url(url: str) -> str:
    return url.replace("\\", "\\\\").replace(")", "\\)")


NO_ANSWER = "no answer"


@dataclass(frozen=True)
class OutgoingMessage:
    delivery_id: str
    club_id: str
    kind: str
    to: str  # chat id, e-mail address or user id (in-app)
    title: str
    body: str
    link: str | None = None
    link_label: str = "Open"


@dataclass(frozen=True)
class DeliveryResult:
    ok: bool
    error: str | None = None
    retry: bool = True  # False: permanent failure (e.g. chat not found), do not retry
    # The message left the application and no answer came back: it may have arrived. The
    # queue does not repeat a broadcast then (see ``guard``); reminders are repeated.
    unconfirmed: bool = False

    @classmethod
    def success(cls) -> DeliveryResult:
        return cls(True)

    @classmethod
    def failed(cls, error: str, *, retry: bool = True, unconfirmed: bool = False) -> DeliveryResult:
        return cls(False, error[:200], retry, unconfirmed)


class NotificationChannel(Protocol):
    name: str

    def send(self, message: OutgoingMessage) -> DeliveryResult: ...


# ---- Telegram -------------------------------------------------------------------------------


class TelegramChannel:
    """Telegram Bot API over HTTPS (sendMessage with MarkdownV2)."""

    name = "telegram"

    def __init__(
        self,
        token: str | None,
        *,
        api_url: str = "https://api.telegram.org",
        client: httpx.Client | None = None,
        timeout: float = 15.0,
    ) -> None:
        self._token = token
        self._api = api_url.rstrip("/")
        self._client = client
        self._timeout = timeout

    @classmethod
    def from_settings(
        cls, s: NotifySettings, client: httpx.Client | None = None
    ) -> TelegramChannel:
        return cls(s.token, api_url=s.telegram_api_url, client=client)

    @property
    def configured(self) -> bool:
        return bool(self._token)

    def _call(self, method: str, payload: dict[str, Any]) -> tuple[bool, Any, str | None]:
        """POST a Bot API method. Returns (ok, result, short error). Never raises. The
        result of a request that left without an answer is ``NO_ANSWER``."""
        if not self._token:
            return (
                False,
                None,
                "Telegram bot token is not configured (SCM_NOTIFY_TELEGRAM_BOT_TOKEN)",
            )
        url = f"{self._api}/bot{self._token}/{method}"
        try:
            if self._client is not None:
                resp = self._client.post(url, json=payload, timeout=self._timeout)
            else:
                with httpx.Client(timeout=self._timeout) as c:
                    resp = c.post(url, json=payload)
        except httpx.HTTPError as e:
            # Of these Telegram heard nothing; of the others it may have.
            unsent = isinstance(e, httpx.ConnectError | httpx.ConnectTimeout | httpx.PoolTimeout)
            # The exception text may contain the URL (with the token): never use it.
            error = f"Telegram is unreachable ({type(e).__name__})"
            return False, None if unsent else NO_ANSWER, error
        try:
            data = resp.json()
        except ValueError:
            return False, None, f"Telegram HTTP {resp.status_code}"
        if resp.status_code == 200 and data.get("ok"):
            return True, data.get("result"), None
        desc = str(data.get("description") or "").replace(self._token, "***")[:120]
        return False, resp.status_code, f"Telegram {resp.status_code}: {desc}".strip()

    def send(self, message: OutgoingMessage) -> DeliveryResult:
        text = f"*{escape_md(message.title)}*"
        if message.body:
            text += "\n" + escape_md(message.body)
        if message.link:
            text += f"\n\n[{escape_md(message.link_label)}]({_escape_md_url(message.link)})"
        ok, status, error = self._call(
            "sendMessage",
            {
                "chat_id": message.to,
                "text": text,
                "parse_mode": "MarkdownV2",
                "disable_web_page_preview": True,
            },
        )
        if ok:
            return DeliveryResult.success()
        # 400 (chat not found, bad request) and 403 (bot blocked/kicked) will not heal
        # by themselves; 429/5xx/network errors are retried with backoff.
        permanent = isinstance(status, int) and status in (400, 403)
        return DeliveryResult.failed(
            error or "Telegram error", retry=not permanent, unconfirmed=status == NO_ANSWER
        )

    def send_plain(self, chat_id: str | int, text: str, *, preview: bool = True) -> bool:
        """A short service reply (linking confirmation); best effort. ``preview=False``
        keeps Telegram from opening a link in the text to show its preview."""
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
        if not preview:
            payload["disable_web_page_preview"] = True
        ok, _, _ = self._call("sendMessage", payload)
        return ok

    def get_updates(
        self, offset: int | None, allowed: list[str] | None = None
    ) -> tuple[list[dict[str, Any]], str | None]:
        payload: dict[str, Any] = {
            "timeout": 0,
            "allowed_updates": allowed or ["message", "channel_post"],
        }
        if offset is not None:
            payload["offset"] = offset
        ok, result, error = self._call("getUpdates", payload)
        return (list(result or []) if ok else []), error

    # ---- polls (the polls module) ----------------------------------------------------------

    def _sent(self, method: str, payload: dict[str, Any]) -> tuple[DeliveryResult, dict[str, Any]]:
        ok, result, error = self._call(method, payload)
        if ok:
            return DeliveryResult.success(), result if isinstance(result, dict) else {}
        permanent = result in (400, 403)
        failed = DeliveryResult.failed(
            error or "Telegram error", retry=not permanent, unconfirmed=result == NO_ANSWER
        )
        return failed, {}

    def send_poll(
        self,
        chat_id: str | int,
        question: str,
        options: Sequence[str],
        *,
        multiple: bool = False,
        close_date: int | None = None,
    ) -> tuple[DeliveryResult, dict[str, Any]]:
        """``sendPoll``: a native poll that is not anonymous, so the bot is told who
        answered (update ``poll_answer``). Returns the sent message too: its
        ``message_id`` and ``poll.id``. ``close_date``: a Unix time 5 to 2 628 000
        seconds ahead."""
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "question": question,
            "options": [{"text": text} for text in options],
            "is_anonymous": False,
            "allows_multiple_answers": multiple,
        }
        if close_date is not None:
            payload["close_date"] = close_date
        return self._sent("sendPoll", payload)

    def stop_poll(self, chat_id: str | int, message_id: int) -> DeliveryResult:
        """``stopPoll``: nobody can answer the native poll any more."""
        return self._sent("stopPoll", {"chat_id": chat_id, "message_id": message_id})[0]

    def send_buttons(
        self, chat_id: str | int, text: str, buttons: Sequence[tuple[str, str]]
    ) -> tuple[DeliveryResult, dict[str, Any]]:
        """A plain text with a column of buttons, ``(label, callback data)``: a press
        comes back as the update ``callback_query``. The data is at most 64 bytes."""
        keyboard = [[{"text": label, "callback_data": data}] for label, data in buttons]
        return self._sent(
            "sendMessage",
            {"chat_id": chat_id, "text": text, "reply_markup": {"inline_keyboard": keyboard}},
        )

    def edit_plain(self, chat_id: str | int, message_id: int, text: str) -> DeliveryResult:
        """Replace the bot's own message; without ``reply_markup`` its buttons go too."""
        return self._sent(
            "editMessageText", {"chat_id": chat_id, "message_id": message_id, "text": text}
        )[0]

    def answer_callback(self, query_id: str, text: str) -> None:
        """The short notice over the chat after a press; best effort (Telegram takes it
        only soon after the press)."""
        self._call("answerCallbackQuery", {"callback_query_id": query_id, "text": text[:200]})


# ---- e-mail ---------------------------------------------------------------------------------

ConfigLookup = Callable[[str], SmtpConfig | None]  # club id -> settings in effect


class EmailChannel:
    """SMTP with STARTTLS (default), implicit TLS (port 465) or plain (local relay).

    The settings of each message's club come from ``configs`` (the server's
    ``SCM_NOTIFY_SMTP_*`` or the club's page, see :mod:`.outgoing`); without it, from the
    environment only."""

    name = "email"

    def __init__(
        self,
        settings: NotifySettings,
        smtp_factory: SmtpFactory | None = None,
        configs: ConfigLookup | None = None,
    ) -> None:
        self._s = settings
        self._factory = smtp_factory
        self._configs = configs

    @property
    def configured(self) -> bool:
        return self._s.smtp_configured

    def send(self, message: OutgoingMessage) -> DeliveryResult:
        config = self._configs(message.club_id) if self._configs else env_config(self._s)
        if config is None:
            return DeliveryResult.failed(
                "SMTP is not configured (Settings -> club mail, or SCM_NOTIFY_SMTP_HOST "
                "and SCM_NOTIFY_SMTP_FROM)"
            )
        body = message.body
        if message.link:
            body += f"\n\n{message.link_label}: {message.link}"
        error = send_mail(config, message.to, message.title, body, self._factory)
        if error is None:
            return DeliveryResult.success()
        if error == "recipient":
            return DeliveryResult.failed("SMTP: recipient refused", retry=False)
        if error.startswith("auth"):
            return DeliveryResult.failed(f"SMTP authentication failed {error[5:]}".strip())
        return DeliveryResult.failed(f"SMTP {error}", unconfirmed=error.endswith(MAYBE_SENT))


# ---- log and in-app -------------------------------------------------------------------------


class LogChannel:
    """Writes to the application log instead of sending (dev/test, dry run). Only ids
    are logged, never names or addresses."""

    name = "log"

    def __init__(self, replaces: str = "log") -> None:
        self.replaces = replaces

    def send(self, message: OutgoingMessage) -> DeliveryResult:
        log.info(
            "Dry run: delivery %s (%s, %s) written to the log instead of sending",
            message.delivery_id,
            self.replaces,
            message.kind,
        )
        return DeliveryResult.success()


class InAppChannel:
    """Stores the message in the user's in-app notification list."""

    name = "in_app"

    def __init__(self, session: Session) -> None:
        self.session = session

    def send(self, message: OutgoingMessage) -> DeliveryResult:
        self.session.add(
            Notification(
                club_id=message.club_id,
                user_id=message.to,
                kind=message.kind,
                title=message.title[:200],
                body=message.body,
                link=message.link,
            )
        )
        return DeliveryResult.success()
