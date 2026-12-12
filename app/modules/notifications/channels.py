"""Delivery channels behind one small interface.

Every channel returns a :class:`DeliveryResult` and never raises for delivery problems:
a missing configuration or an unreachable server is a failed delivery with a short reason
(retried later by the dispatch job), never an exception in the caller. Error texts never
contain the bot token, the SMTP password or the message content.
"""

from __future__ import annotations

import contextlib
import logging
import smtplib
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Any, Protocol

import httpx
from sqlalchemy.orm import Session

from app.modules.notifications.models import Notification
from app.modules.notifications.settings import NotifySettings

log = logging.getLogger("scm.notifications")

_MD_SPECIAL = set("_*[]()~`>#+-=|{}.!\\")


def escape_md(text: str) -> str:
    """Escape text for Telegram MarkdownV2 (every special character, see the Bot API)."""
    return "".join("\\" + ch if ch in _MD_SPECIAL else ch for ch in text)


def _escape_md_url(url: str) -> str:
    return url.replace("\\", "\\\\").replace(")", "\\)")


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

    @classmethod
    def success(cls) -> DeliveryResult:
        return cls(True)

    @classmethod
    def failed(cls, error: str, *, retry: bool = True) -> DeliveryResult:
        return cls(False, error[:200], retry)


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
        """POST a Bot API method. Returns (ok, result, short error). Never raises."""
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
            # The exception text may contain the URL (with the token): never use it.
            return False, None, f"Telegram is unreachable ({type(e).__name__})"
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
        return DeliveryResult.failed(error or "Telegram error", retry=not permanent)

    def send_plain(self, chat_id: str | int, text: str) -> bool:
        """A short service reply (linking confirmation); best effort."""
        ok, _, _ = self._call("sendMessage", {"chat_id": chat_id, "text": text})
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


# ---- e-mail ---------------------------------------------------------------------------------

SmtpFactory = Callable[[NotifySettings], Any]


def _default_smtp(s: NotifySettings) -> Any:
    assert s.smtp_host is not None
    if s.smtp_tls == "ssl":
        return smtplib.SMTP_SSL(
            s.smtp_host, s.smtp_port, timeout=s.smtp_timeout, context=ssl.create_default_context()
        )
    smtp = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=s.smtp_timeout)
    if s.smtp_tls == "starttls":
        smtp.starttls(context=ssl.create_default_context())
    return smtp


class EmailChannel:
    """SMTP with STARTTLS (default), implicit TLS (port 465) or plain (local relay)."""

    name = "email"

    def __init__(self, settings: NotifySettings, smtp_factory: SmtpFactory | None = None) -> None:
        self._s = settings
        self._factory = smtp_factory or _default_smtp

    @property
    def configured(self) -> bool:
        return self._s.smtp_configured

    def send(self, message: OutgoingMessage) -> DeliveryResult:
        s = self._s
        if not s.smtp_configured:
            return DeliveryResult.failed(
                "SMTP is not configured (SCM_NOTIFY_SMTP_HOST, SCM_NOTIFY_SMTP_FROM)"
            )
        mail = EmailMessage()
        mail["Subject"] = message.title
        mail["From"] = s.smtp_from
        mail["To"] = message.to
        body = message.body
        if message.link:
            body += f"\n\n{message.link_label}: {message.link}"
        mail.set_content(body)
        try:
            smtp = self._factory(s)
            try:
                if s.smtp_user:
                    password = s.smtp_password.get_secret_value() if s.smtp_password else ""
                    smtp.login(s.smtp_user, password)
                smtp.send_message(mail)
            finally:
                with contextlib.suppress(smtplib.SMTPException, OSError):
                    smtp.quit()
        except smtplib.SMTPRecipientsRefused:
            return DeliveryResult.failed("SMTP: recipient refused", retry=False)
        except smtplib.SMTPAuthenticationError as e:
            return DeliveryResult.failed(f"SMTP authentication failed ({e.smtp_code})")
        except smtplib.SMTPResponseException as e:
            return DeliveryResult.failed(f"SMTP error {e.smtp_code}")
        except (smtplib.SMTPException, OSError) as e:
            return DeliveryResult.failed(f"SMTP server is unreachable ({type(e).__name__})")
        return DeliveryResult.success()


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
