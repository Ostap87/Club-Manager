"""Parsing of RFC 5322 messages with the standard ``email`` package (``policy.default``
decodes RFC 2047 headers such as ``=?UTF-8?B?...?=`` and Cyrillic in KOI8-U or
Windows-1251). Broken encodings never raise: they degrade to replacement characters."""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email import policy
from email.headerregistry import Address
from email.message import EmailMessage, Message
from email.parser import BytesHeaderParser, BytesParser
from email.utils import getaddresses, parsedate_to_datetime
from typing import Any

from app.modules.mail.sanitize import has_remote_images, sanitize

SNIPPET = 200
MAX_TEXT = 1_000_000
_WS = re.compile(r"\s+")
_MSGID = re.compile(r"<[^<>\s]+>")


@dataclass
class Headers:
    message_id: str | None = None
    in_reply_to: str | None = None
    refs: str | None = None
    from_name: str | None = None
    from_addr: str | None = None
    to: list[list[str]] = field(default_factory=list)
    cc: list[list[str]] = field(default_factory=list)
    reply_to: str | None = None
    subject: str | None = None
    date: datetime | None = None
    has_attachments: bool = False

    @property
    def thread_key(self) -> str | None:
        """The first message id of the references chain (or the own id)."""
        ids = _MSGID.findall(self.refs or "")
        if ids:
            return str(ids[0])[:998]
        if self.in_reply_to:
            found = _MSGID.findall(self.in_reply_to)
            if found:
                return str(found[0])[:998]
        return self.message_id


@dataclass
class AttachmentInfo:
    index: int
    filename: str
    content_type: str
    size: int


@dataclass
class Body:
    text: str | None
    html: str | None  # sanitized
    remote_images: bool
    attachments: list[AttachmentInfo]


def _header(msg: Message, name: str) -> str | None:
    try:
        value = msg.get(name)
    except Exception:  # a malformed header must not break the sync
        value = None
    if value is None:
        return None
    text = _WS.sub(" ", str(value)).strip()
    return text or None


def _addresses(msg: Message, name: str) -> list[list[str]]:
    try:
        values = msg.get_all(name) or []
        pairs = getaddresses([str(v) for v in values])
    except Exception:
        return []
    out: list[list[str]] = []
    for display, addr in pairs:
        addr = addr.strip().lower()
        if addr and "@" in addr:
            out.append([display.strip()[:300], addr[:254]])
    return out


def _date(msg: Message) -> datetime | None:
    raw = _header(msg, "Date")
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if dt is None:
        return None
    # Stored in UTC: SQLite keeps no offset.
    try:
        return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
    except (OverflowError, ValueError):  # e.g. year 9999 with a negative offset
        return None


def parse_headers(raw: bytes) -> Headers:
    msg = BytesHeaderParser(policy=policy.default).parsebytes(raw)
    sender = _addresses(msg, "From")
    reply_to = _addresses(msg, "Reply-To")
    ctype = (_header(msg, "Content-Type") or "").lower()
    return Headers(
        message_id=(_header(msg, "Message-ID") or "")[:998] or None,
        in_reply_to=(_header(msg, "In-Reply-To") or "")[:998] or None,
        refs=_header(msg, "References"),
        from_name=(sender[0][0] or None) if sender else None,
        from_addr=sender[0][1] if sender else None,
        to=_addresses(msg, "To"),
        cc=_addresses(msg, "Cc"),
        reply_to=reply_to[0][1] if reply_to else None,
        subject=(_header(msg, "Subject") or "")[:998] or None,
        date=_date(msg),
        has_attachments="multipart/mixed" in ctype,
    )


def _content(part: Message) -> str:
    try:
        value = part.get_content()  # type: ignore[attr-defined]
        if isinstance(value, bytes):
            value = value.decode("utf-8", "replace")
        return str(value)
    except (LookupError, UnicodeError, ValueError, AssertionError, KeyError):
        payload = part.get_payload(decode=True)
        if isinstance(payload, bytes):
            charset = part.get_content_charset() or "utf-8"
            try:
                return payload.decode(charset, "replace")
            except LookupError:
                return payload.decode("utf-8", "replace")
        return ""


def _is_attachment(part: Message) -> bool:
    if part.is_multipart():
        return False
    if part.get_content_disposition() == "attachment":
        return True
    return bool(part.get_filename()) and part.get_content_type() not in ("text/plain", "text/html")


def parse_message(raw: bytes) -> tuple[EmailMessage, Body]:
    msg: Any = BytesParser(policy=policy.default).parsebytes(raw)
    text = html = None
    text_part = html_part = None
    # A broken MIME tree must not stop the sync: the message is shown without a body.
    with contextlib.suppress(Exception):
        text_part = msg.get_body(preferencelist=("plain",))
        html_part = msg.get_body(preferencelist=("html",))
    if text_part is not None:
        text = _content(text_part)[:MAX_TEXT]
    if html_part is not None:
        html = sanitize(_content(html_part))
    attachments: list[AttachmentInfo] = []
    for part in attachment_parts(msg):
        payload = part.get_payload(decode=True)
        attachments.append(
            AttachmentInfo(
                index=len(attachments),
                filename=safe_filename(part.get_filename() or "", len(attachments)),
                content_type=part.get_content_type()[:127],
                size=len(payload) if isinstance(payload, bytes) else 0,
            )
        )
    if not text and html:
        text = html_to_text(html)
    return msg, Body(text, html or None, bool(html and has_remote_images(html)), attachments)


def attachment_parts(msg: Message) -> list[Message]:
    return [p for p in msg.walk() if _is_attachment(p)]


_UNSAFE_NAME = re.compile(r'[\x00-\x1f<>:"/\\|?*]+')


def safe_filename(name: str, index: int) -> str:
    name = _UNSAFE_NAME.sub("_", name).strip(" .")
    return (name or f"attachment-{index + 1}")[:255]


_TAG = re.compile(r"<[^>]+>")


def html_to_text(clean_html: str) -> str:
    import html as html_lib

    text = re.sub(r"<(br|/p|/div|/tr|/li|/h\d)\b[^>]*>", "\n", clean_html, flags=re.I)
    text = html_lib.unescape(_TAG.sub("", text))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def snippet_of(text: str | None) -> str | None:
    if not text:
        return None
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith(">")]
    return _WS.sub(" ", " ".join(lines)).strip()[:SNIPPET] or None


def format_address(name: str | None, addr: str) -> str:
    try:
        return str(Address(display_name=name or "", addr_spec=addr))
    except (ValueError, IndexError):
        return addr
