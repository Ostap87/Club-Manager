"""A small Telegram Bot API client for the hub (posting, editing, files, chat checks)
with the rate limits of the Bot API, Telegram HTML escaping and the dry-run mode.

Never logs or returns the token: error texts are built from the status code and
Telegram's short description with the token masked. Only the background jobs use it;
web requests never call Telegram.
"""

from __future__ import annotations

import html
import itertools
import json
import logging
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

import httpx

from app.core.config import get_settings
from app.modules.notifications.settings import get_notify_settings
from app.modules.telegram_hub.settings import hub_settings

log = logging.getLogger("scm.telegram_hub")

_TOKEN_IN_URL = re.compile(r"/bot\d+:[A-Za-z0-9_-]+")


class _RedactBotToken(logging.Filter):
    """httpx logs every request URL at INFO, and Bot API URLs carry the token
    (``/bot<token>/method``): mask it in those records, whoever made the call."""

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        if "/bot" in msg:
            record.msg, record.args = _TOKEN_IN_URL.sub("/bot***", msg), None
        return True


def install_log_filter() -> None:
    for name in ("httpx", "httpcore"):
        logger = logging.getLogger(name)
        if not any(isinstance(f, _RedactBotToken) for f in logger.filters):
            logger.addFilter(_RedactBotToken())


install_log_filter()

# Tests install an ``httpx.MockTransport`` here; None = real HTTPS.
transport: httpx.BaseTransport | None = None
# Tests replace the sleep of the rate limiter.
sleep: Callable[[float], None] = time.sleep

TEXT_LIMIT = 4096
CAPTION_LIMIT = 1024


class BotError(Exception):
    """A failed Bot API call: ``permanent`` errors (400/403) are not retried;
    ``retry_after`` comes from a 429 answer."""

    def __init__(
        self, message: str, *, permanent: bool = False, retry_after: int | None = None
    ) -> None:
        super().__init__(message)
        self.message = message[:200]
        self.permanent = permanent
        self.retry_after = retry_after
        # The request left this machine but no answer came back: Telegram may have
        # carried it out. Sends are then never repeated automatically.
        self.unconfirmed = False


class NotConfigured(BotError):
    def __init__(self) -> None:
        super().__init__("telegram_hub.error.no_token")


def storage_ext(name: str | None) -> str:
    """Extension for a storage key (``[a-z0-9]{1,5}``) from any file name."""
    ext = (name or "").rsplit(".", 1)[-1] if "." in (name or "") else ""
    return re.sub(r"[^a-z0-9]", "", ext.lower())[:5] or "bin"


# ---- formatting ------------------------------------------------------------------------


def esc(text: Any) -> str:
    """Escape user content for Telegram HTML (``<``, ``>``, ``&``; quotes for attributes)."""
    return html.escape(str(text or ""), quote=True)


_ALLOWED_TAGS = re.compile(
    r"</?(b|strong|i|em|u|ins|s|strike|del|code|pre|blockquote|tg-spoiler)>"
    r'|<a href="(?:https?://|tg://)[^"<>]{1,2000}">|</a>',
    re.IGNORECASE,
)


def clean_html(text: str) -> str:
    """Text typed in the composer: keep the tags Telegram understands (``<b>``, ``<i>``,
    ``<u>``, ``<s>``, ``<code>``, ``<pre>``, ``<blockquote>``, http(s) links), escape
    everything else so a stray ``<`` or ``&`` never breaks the message."""
    out: list[str] = []
    pos = 0
    for m in _ALLOWED_TAGS.finditer(text):
        out.append(_escape_text(text[pos : m.start()]))
        tag = m.group(0)
        # Tag names in lower case (the balancer and Telegram expect that); a link keeps
        # its address as typed.
        out.append('<a href="' + tag[9:] if tag[:9].lower() == '<a href="' else tag.lower())
        pos = m.end()
    out.append(_escape_text(text[pos:]))
    return _balance("".join(out))


_ENTITY = re.compile(r"&(?:amp|lt|gt|quot|#\d{1,7}|#x[0-9a-fA-F]{1,6});")


def _escape_text(text: str) -> str:
    """Escape ``<``, ``>`` and ``&`` but keep entities that are already there: filled
    templates come back from the composer escaped once (``O&#x27;Brien``)."""
    out: list[str] = []
    pos = 0
    for m in _ENTITY.finditer(text):
        out.append(html.escape(text[pos : m.start()], quote=False))
        out.append(m.group(0))
        pos = m.end()
    out.append(html.escape(text[pos:], quote=False))
    return "".join(out)


def _balance(text: str) -> str:
    """Drop closing tags without an opening one and close tags left open (Telegram
    rejects unbalanced HTML)."""
    stack: list[str] = []
    out: list[str] = []
    for part in re.split(r"(</?[a-z-]+(?: [^>]*)?>)", text):
        m = re.fullmatch(r"<(/?)([a-z-]+)(?: [^>]*)?>", part)
        if not m:
            out.append(part)
            continue
        closing, tag = m.group(1) == "/", m.group(2).lower()
        if not closing:
            stack.append(tag)
            out.append(part)
        elif tag in stack:
            while stack:
                top = stack.pop()
                out.append(f"</{top}>")
                if top == tag:
                    break
    out.extend(f"</{t}>" for t in reversed(stack))
    return "".join(out)


def plain(text: str) -> str:
    """Telegram HTML -> plain text (history previews)."""
    return html.unescape(re.sub(r"<[^>]+>", "", text or ""))


# ---- rate limits ------------------------------------------------------------------------


class RateLimiter:
    """At most ``per_second`` calls per second overall and ``per_group_minute`` messages per
    minute to one group or channel (negative chat ids), plus a global pause after a 429."""

    def __init__(self, per_second: int, per_group_minute: int) -> None:
        self.per_second = per_second
        self.per_group_minute = per_group_minute
        self._lock = threading.Lock()
        self._recent: deque[float] = deque()
        self._groups: dict[str, deque[float]] = {}
        self.paused_until = 0.0
        self.clock: Callable[[], float] = time.monotonic

    def wait(self, chat_id: str | int | None) -> None:
        while True:
            with self._lock:
                delay = self._delay(chat_id)
                if delay <= 0:
                    now = self.clock()
                    self._recent.append(now)
                    if chat_id is not None and str(chat_id).startswith("-"):
                        self._groups.setdefault(str(chat_id), deque()).append(now)
                    return
            sleep(delay)

    def _delay(self, chat_id: str | int | None) -> float:
        now = self.clock()
        delay = max(0.0, self.paused_until - now)
        while self._recent and now - self._recent[0] >= 1.0:
            self._recent.popleft()
        if len(self._recent) >= self.per_second:
            delay = max(delay, 1.0 - (now - self._recent[0]))
        if chat_id is not None and str(chat_id).startswith("-"):
            q = self._groups.setdefault(str(chat_id), deque())
            while q and now - q[0] >= 60.0:
                q.popleft()
            if len(q) >= self.per_group_minute:
                delay = max(delay, 60.0 - (now - q[0]))
        return delay

    def pause(self, seconds: float) -> None:
        with self._lock:
            self.paused_until = max(self.paused_until, self.clock() + seconds)

    def group_wait(self, chat_id: str | int) -> float:
        """Seconds until the next message to this group is allowed (0 = now)."""
        with self._lock:
            return self._delay(chat_id)


_limiter: RateLimiter | None = None


def limiter() -> RateLimiter:
    global _limiter
    if _limiter is None:
        s = hub_settings()
        _limiter = RateLimiter(s.per_second, s.per_group_minute)
    return _limiter


def reset_limiter() -> None:
    global _limiter
    _limiter = None


# ---- the client ------------------------------------------------------------------------

_fake_ids = itertools.count(1000)


def _reply(message_id: int) -> dict[str, Any]:
    # The answer is still sent when the member deleted their question meanwhile.
    return {"message_id": message_id, "allow_sending_without_reply": True}


class BotApi:
    def __init__(
        self,
        token: str | None,
        *,
        api_url: str = "https://api.telegram.org",
        dry_run: bool = False,
        timeout: float = 20.0,
        username: str | None = None,
    ) -> None:
        self._token = token
        self._api = api_url.rstrip("/")
        self.dry_run = dry_run
        self.timeout = timeout
        self.username = username

    @property
    def configured(self) -> bool:
        return bool(self._token)

    def _mask(self, text: str) -> str:
        return text.replace(self._token, "***") if self._token else text

    def call(
        self,
        method: str,
        payload: dict[str, Any] | None = None,
        *,
        files: dict[str, tuple[str, bytes]] | None = None,
        chat_id: str | int | None = None,
        limited: bool = False,
    ) -> Any:
        if not self._token:
            raise NotConfigured()
        if limited:
            limiter().wait(chat_id)
        url = f"{self._api}/bot{self._token}/{method}"
        try:
            with httpx.Client(timeout=self.timeout, transport=transport) as c:
                if files:
                    data = {k: str(v) for k, v in (payload or {}).items() if v is not None}
                    resp = c.post(url, data=data, files=files)
                else:
                    resp = c.post(url, json=payload or {})
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as e:
            # Nothing was sent. The exception text may contain the URL with the token:
            # never use it.
            raise BotError(f"telegram_hub.error.network:{type(e).__name__}") from None
        except httpx.HTTPError as e:
            err = BotError(f"telegram_hub.error.network:{type(e).__name__}")
            err.unconfirmed = True
            raise err from None
        try:
            data = resp.json()
        except ValueError:
            raise BotError(f"HTTP {resp.status_code}", permanent=False) from None
        if resp.status_code == 200 and data.get("ok"):
            return data.get("result")
        desc = self._mask(str(data.get("description") or ""))[:150]
        if resp.status_code == 429:
            retry = int((data.get("parameters") or {}).get("retry_after") or 5)
            limiter().pause(retry)
            raise BotError(f"429 {desc}".strip(), retry_after=retry)
        permanent = resp.status_code in (400, 403, 404)
        raise BotError(f"{resp.status_code} {desc}".strip(), permanent=permanent)

    # ---- sending ------------------------------------------------------------------------

    def _fake(self, chat_id: str | int, what: str) -> int:
        log.info("Dry run: Telegram %s to a chat written to the log instead of sending", what)
        return next(_fake_ids)

    def send_text(
        self, chat_id: str | int, text: str, *, silent: bool = False, reply_to: int | None = None
    ) -> int:
        if self.dry_run:
            return self._fake(chat_id, "message")
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text[:TEXT_LIMIT],
            "parse_mode": "HTML",
            "disable_notification": silent,
            "link_preview_options": {"is_disabled": True},
        }
        if reply_to is not None:
            payload["reply_parameters"] = _reply(reply_to)
        result = self.call("sendMessage", payload, chat_id=chat_id, limited=True)
        return int(result["message_id"])

    def send_file(
        self,
        chat_id: str | int,
        kind: str,
        data: bytes,
        filename: str,
        caption: str = "",
        *,
        silent: bool = False,
        reply_to: int | None = None,
    ) -> int:
        if self.dry_run:
            return self._fake(chat_id, kind)
        method, field = ("sendPhoto", "photo") if kind == "photo" else ("sendDocument", "document")
        result = self.call(
            method,
            {
                "chat_id": chat_id,
                "caption": caption[:CAPTION_LIMIT] or None,
                "parse_mode": "HTML" if caption else None,
                "disable_notification": "true" if silent else "false",
                # Multipart fields are strings: the object goes as JSON text.
                "reply_parameters": json.dumps(_reply(reply_to)) if reply_to is not None else None,
            },
            files={field: (filename, data)},
            chat_id=chat_id,
            limited=True,
        )
        return int(result["message_id"])

    def edit(self, chat_id: str | int, message_id: int, text: str, *, caption: bool) -> None:
        if self.dry_run:
            self._fake(chat_id, "edit")
            return
        method = "editMessageCaption" if caption else "editMessageText"
        payload: dict[str, Any] = {"chat_id": chat_id, "message_id": message_id}
        payload["caption" if caption else "text"] = text[: CAPTION_LIMIT if caption else TEXT_LIMIT]
        payload["parse_mode"] = "HTML"
        try:
            self.call(method, payload, chat_id=chat_id, limited=True)
        except BotError as e:
            if "not modified" not in e.message:
                raise

    def delete(self, chat_id: str | int, message_id: int) -> None:
        if self.dry_run:
            self._fake(chat_id, "delete")
            return
        self.call("deleteMessage", {"chat_id": chat_id, "message_id": message_id})

    def pin(self, chat_id: str | int, message_id: int, *, silent: bool) -> None:
        if self.dry_run:
            return
        self.call(
            "pinChatMessage",
            {"chat_id": chat_id, "message_id": message_id, "disable_notification": silent},
        )

    # ---- chats, files, status -----------------------------------------------------------

    def get_me(self) -> dict[str, Any]:
        if self.dry_run:
            return {"id": 0, "username": self.username or "dry_run_bot", "dry_run": True}
        return dict(self.call("getMe"))

    def webhook_url(self) -> str:
        if self.dry_run:
            return ""
        return str((self.call("getWebhookInfo") or {}).get("url") or "")

    def get_chat(self, chat_id: str | int) -> dict[str, Any]:
        return dict(self.call("getChat", {"chat_id": chat_id}))

    def get_member(self, chat_id: str | int, user_id: int) -> dict[str, Any]:
        return dict(self.call("getChatMember", {"chat_id": chat_id, "user_id": user_id}))

    def invite_link(self, chat_id: str | int, name: str) -> str:
        if self.dry_run:
            return f"https://t.me/+dry-run-{abs(hash(str(chat_id))) % 10_000}"
        result = self.call("createChatInviteLink", {"chat_id": chat_id, "name": name[:32]})
        return str(result["invite_link"])

    def download(self, file_id: str, max_bytes: int) -> bytes:
        """getFile + download; BotError(permanent) when the file is too large."""
        info = self.call("getFile", {"file_id": file_id})
        size = int(info.get("file_size") or 0)
        if size > max_bytes:
            raise BotError("too_large", permanent=True)
        path = str(info.get("file_path") or "")
        url = f"{self._api}/file/bot{self._token}/{path}"
        try:
            with httpx.Client(timeout=self.timeout, transport=transport) as c:
                resp = c.get(url)
        except httpx.HTTPError as e:
            raise BotError(f"telegram_hub.error.network:{type(e).__name__}") from None
        if resp.status_code != 200:
            raise BotError(f"HTTP {resp.status_code}", permanent=resp.status_code == 404)
        if len(resp.content) > max_bytes:
            raise BotError("too_large", permanent=True)
        return resp.content


def make_bot() -> BotApi:
    s = get_notify_settings()
    env = get_settings().env
    return BotApi(
        s.token,
        api_url=s.telegram_api_url,
        dry_run=s.is_dry_run(env),
        timeout=hub_settings().timeout_seconds,
        username=s.telegram_bot_username,
    )
