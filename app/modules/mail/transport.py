"""IMAP and SMTP access behind small interfaces, implemented with the standard library
(``imaplib``, ``smtplib``, ``ssl``): no extra dependency, every provider works, and the
tests replace :data:`connector` / :data:`sender` with in-process fakes.

Errors are reduced to short codes (``auth``, ``network``, ``timeout``, ``tls``,
``server``, ``recipients``...). Server messages are never stored or logged: they can
contain addresses.
"""

from __future__ import annotations

import base64
import contextlib
import imaplib
import re
import smtplib
import socket
import ssl
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

from app.modules.mail.models import FolderRole


class MailError(Exception):
    def __init__(self, code: str, *, transient: bool = True) -> None:
        super().__init__(code)
        self.code = code
        self.transient = transient


class AuthFailed(MailError):
    """The server refused the login. ``smtp_code`` (535, 534, 530...) goes into the code,
    the server's text never does."""

    def __init__(self, smtp_code: int | None = None) -> None:
        super().__init__(f"auth_{smtp_code}" if smtp_code else "auth", transient=False)
        self.smtp_code = smtp_code


# IMAP response codes of a login refused for a while, not for a wrong password (RFC 5530).
_IMAP_BUSY = ("[UNAVAILABLE]", "[LIMIT]", "[INUSE]")


def smtp_auth_error(code: int | None) -> MailError:
    """A refused SMTP login: a 4xx code is temporary (the next run retries)."""
    if code is not None and 400 <= code < 500:
        return MailError(f"auth_{code}")
    return AuthFailed(code)


def _first_code(recipients: Any) -> int | None:
    codes = [v[0] for v in (recipients or {}).values() if isinstance(v, tuple) and v]
    return min(codes) if codes else None


@dataclass(frozen=True)
class ServerConfig:
    host: str
    port: int
    security: str  # ssl / starttls / none
    username: str
    password: str
    timeout: float = 30.0


@dataclass(frozen=True)
class RemoteFolder:
    raw_name: str
    name: str
    flags: frozenset[str]


@dataclass(frozen=True)
class FolderStatus:
    uidvalidity: int
    exists: int


@dataclass(frozen=True)
class RemoteHeader:
    uid: int
    flags: frozenset[str]
    size: int
    header: bytes


class ImapSession(Protocol):
    def folders(self) -> list[RemoteFolder]: ...
    def select(self, raw_name: str, *, readonly: bool = True) -> FolderStatus: ...
    def uids_since(self, min_uid: int, since: date | None) -> list[int]: ...
    def headers(self, uids: Sequence[int]) -> list[RemoteHeader]: ...
    def flags(self, uids: Sequence[int]) -> dict[int, frozenset[str]]: ...
    def message(self, uid: int) -> bytes | None: ...
    def store(self, uids: Sequence[int], flag: str, *, add: bool) -> None: ...
    def move(self, uids: Sequence[int], dest_raw_name: str) -> None: ...
    def append(self, raw_name: str, raw: bytes, *, seen: bool = True) -> None: ...
    def close(self) -> None: ...


class Connector(Protocol):
    def __call__(self, config: ServerConfig) -> ImapSession: ...


class Sender(Protocol):
    def __call__(
        self, config: ServerConfig, from_addr: str, rcpts: list[str], raw: bytes
    ) -> None: ...


# ---- folder names and roles ----------------------------------------------------------


def decode_utf7(name: str) -> str:
    """IMAP modified UTF-7 (RFC 3501 5.1.3) -> str, e.g. ``&BB0EMAQ0BFYEQQQ7BDAEPQRW-``."""

    def repl(m: re.Match[str]) -> str:
        chunk = m.group(1)
        if chunk == "":
            return "&"
        b64 = chunk.replace(",", "/")
        b64 += "=" * (-len(b64) % 4)

        try:
            return base64.b64decode(b64).decode("utf-16-be")
        except (ValueError, UnicodeDecodeError):
            return m.group(0)

    return re.sub(r"&([^-]*)-", repl, name)


SPECIAL_USE = {
    "\\sent": FolderRole.SENT,
    "\\drafts": FolderRole.DRAFTS,
    "\\archive": FolderRole.ARCHIVE,
    "\\all": FolderRole.ARCHIVE,
    "\\trash": FolderRole.TRASH,
    "\\junk": FolderRole.SPAM,
}
FALLBACK_NAMES = {
    FolderRole.SENT: (
        "sent",
        "sent items",
        "sent mail",
        "sent messages",
        "надіслані",
        "відправлені",
    ),
    FolderRole.DRAFTS: ("drafts", "draft", "чернетки"),
    FolderRole.ARCHIVE: ("archive", "archives", "all mail", "архів"),
    FolderRole.TRASH: ("trash", "deleted", "deleted items", "deleted messages", "bin", "кошик"),
    FolderRole.SPAM: ("spam", "junk", "junk e-mail", "junk email", "спам"),
}


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def imap_date(day: date) -> str:
    """RFC 3501 date (``01-Feb-2026``) without the locale-dependent ``%b``."""
    return f"{day.day:02d}-{_MONTHS[day.month - 1]}-{day.year}"


def folder_role(folder: RemoteFolder) -> FolderRole:
    """SPECIAL-USE flags first, then well-known names (last path segment)."""
    if folder.raw_name.upper() == "INBOX":
        return FolderRole.INBOX
    for flag in folder.flags:
        role = SPECIAL_USE.get(flag.lower())
        if role is not None:
            return role
    leaf = re.split(r"[/.]", folder.name)[-1].strip().casefold()
    for role, names in FALLBACK_NAMES.items():
        if leaf in names:
            return role
    return FolderRole.OTHER


# ---- real IMAP -------------------------------------------------------------------------

_LIST_RE = re.compile(r'^\((?P<flags>[^)]*)\) (?P<delim>"[^"]*"|NIL) (?P<name>.+)$')
_UID_RE = re.compile(rb"UID (\d+)")
_FLAGS_RE = re.compile(rb"FLAGS \(([^)]*)\)")
_SIZE_RE = re.compile(rb"RFC822\.SIZE (\d+)")


def _quote(name: str) -> str:
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _uidset(uids: Sequence[int]) -> str:
    return ",".join(str(u) for u in uids)


def _map_os_error(e: BaseException) -> MailError:
    if isinstance(e, MailError):
        return e
    if isinstance(e, ssl.SSLCertVerificationError):
        return MailError("cert")
    if isinstance(e, ssl.SSLError):
        return MailError("tls")
    if isinstance(e, TimeoutError | socket.timeout):
        return MailError("timeout")
    if isinstance(e, socket.gaierror):
        return MailError("dns")
    if isinstance(e, ConnectionRefusedError):
        return MailError("refused")
    if isinstance(e, OSError):
        return MailError("network")
    return MailError("server")


class StdlibImap:
    def __init__(self, config: ServerConfig) -> None:
        ctx = ssl.create_default_context()
        try:
            if config.security == "ssl":
                self.conn: imaplib.IMAP4 = imaplib.IMAP4_SSL(
                    config.host, config.port, ssl_context=ctx, timeout=config.timeout
                )
            else:
                self.conn = imaplib.IMAP4(config.host, config.port, timeout=config.timeout)
                if config.security == "starttls":
                    self.conn.starttls(ssl_context=ctx)
        except (OSError, imaplib.IMAP4.error) as e:
            raise _map_os_error(e) from None
        try:
            self.conn.login(config.username, config.password)
        except imaplib.IMAP4.abort:  # a dropped connection is not a wrong password
            raise MailError("network") from None
        except imaplib.IMAP4.error as e:
            # The text is looked at here only, never stored or logged.
            if any(tag in str(e).upper() for tag in _IMAP_BUSY):
                raise MailError("busy") from None
            raise AuthFailed() from None
        except OSError as e:
            raise _map_os_error(e) from None
        self._caps = {c.upper() for c in self.conn.capabilities}

    def _cmd(self, fn: Callable[[], tuple[str, Any]]) -> list[Any]:
        try:
            typ, data = fn()
        except imaplib.IMAP4.abort as e:
            raise MailError("network") from e
        except imaplib.IMAP4.error as e:
            raise MailError("server", transient=False) from e
        except OSError as e:
            raise _map_os_error(e) from None
        if typ != "OK":
            raise MailError("server", transient=False)
        return list(data or [])

    def folders(self) -> list[RemoteFolder]:
        out: list[RemoteFolder] = []
        for line in self._cmd(lambda: self.conn.list()):
            if not isinstance(line, bytes):
                continue
            m = _LIST_RE.match(line.decode("utf-8", "replace"))
            if not m:
                continue
            flags = frozenset(f for f in m.group("flags").split() if f)
            if "\\noselect" in {f.lower() for f in flags}:
                continue
            raw = m.group("name")
            if raw.startswith('"') and raw.endswith('"'):
                raw = raw[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            out.append(RemoteFolder(raw, decode_utf7(raw), flags))
        return out

    def select(self, raw_name: str, *, readonly: bool = True) -> FolderStatus:
        data = self._cmd(lambda: self.conn.select(_quote(raw_name), readonly=readonly))
        exists = int(data[0]) if data and isinstance(data[0], bytes) and data[0].isdigit() else 0
        _, uv = self.conn.response("UIDVALIDITY")
        value = uv[0] if uv and uv[0] else b"0"
        return FolderStatus(int(value), exists)

    def uids_since(self, min_uid: int, since: date | None) -> list[int]:
        crit = [f"UID {max(min_uid, 1)}:*"]
        if since is not None:
            crit.append("SINCE " + imap_date(since))
        data = self._cmd(lambda: self.conn.uid("SEARCH", *crit))
        raw = data[0] if data and isinstance(data[0], bytes) else b""
        return sorted(u for u in (int(x) for x in raw.split()) if u >= min_uid)

    def headers(self, uids: Sequence[int]) -> list[RemoteHeader]:
        if not uids:
            return []
        data = self._cmd(
            lambda: self.conn.uid(
                "FETCH", _uidset(uids), "(UID FLAGS RFC822.SIZE BODY.PEEK[HEADER])"
            )
        )
        out: list[RemoteHeader] = []
        for item in data:
            if not isinstance(item, tuple) or len(item) < 2:
                continue
            meta, body = item[0], item[1]
            uid = _UID_RE.search(meta)
            if not uid:
                continue
            flags = _FLAGS_RE.search(meta)
            size = _SIZE_RE.search(meta)
            out.append(
                RemoteHeader(
                    int(uid.group(1)),
                    frozenset(flags.group(1).decode().split()) if flags else frozenset(),
                    int(size.group(1)) if size else 0,
                    body if isinstance(body, bytes) else b"",
                )
            )
        return out

    def flags(self, uids: Sequence[int]) -> dict[int, frozenset[str]]:
        if not uids:
            return {}
        data = self._cmd(lambda: self.conn.uid("FETCH", _uidset(uids), "(UID FLAGS)"))
        out: dict[int, frozenset[str]] = {}
        for item in data:
            meta = item[0] if isinstance(item, tuple) else item
            if not isinstance(meta, bytes):
                continue
            uid, flags = _UID_RE.search(meta), _FLAGS_RE.search(meta)
            if uid:
                out[int(uid.group(1))] = (
                    frozenset(flags.group(1).decode().split()) if flags else frozenset()
                )
        return out

    def message(self, uid: int) -> bytes | None:
        data = self._cmd(lambda: self.conn.uid("FETCH", str(uid), "(BODY.PEEK[])"))
        for item in data:
            if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes):
                return item[1]
        return None

    def store(self, uids: Sequence[int], flag: str, *, add: bool) -> None:
        if uids:
            op = "+FLAGS.SILENT" if add else "-FLAGS.SILENT"
            self._cmd(lambda: self.conn.uid("STORE", _uidset(uids), op, f"({flag})"))

    def move(self, uids: Sequence[int], dest_raw_name: str) -> None:
        if not uids:
            return
        dest = _quote(dest_raw_name)
        if "MOVE" in self._caps:
            self._cmd(lambda: self.conn.uid("MOVE", _uidset(uids), dest))
            return
        self._cmd(lambda: self.conn.uid("COPY", _uidset(uids), dest))
        self.store(uids, "\\Deleted", add=True)
        if "UIDPLUS" in self._caps:
            self._cmd(lambda: self.conn.uid("EXPUNGE", _uidset(uids)))
        else:
            self._cmd(lambda: self.conn.expunge())

    def append(self, raw_name: str, raw: bytes, *, seen: bool = True) -> None:
        flags = "(\\Seen)" if seen else "()"
        stamp = imaplib.Time2Internaldate(time.time())
        self._cmd(lambda: self.conn.append(_quote(raw_name), flags, stamp, raw))

    def close(self) -> None:
        with contextlib.suppress(OSError, imaplib.IMAP4.error):
            self.conn.logout()


def stdlib_connector(config: ServerConfig) -> ImapSession:
    return StdlibImap(config)


def stdlib_sender(config: ServerConfig, from_addr: str, rcpts: list[str], raw: bytes) -> None:
    ctx = ssl.create_default_context()
    try:
        if config.security == "ssl":
            smtp: smtplib.SMTP = smtplib.SMTP_SSL(
                config.host, config.port, context=ctx, timeout=config.timeout
            )
        else:
            smtp = smtplib.SMTP(config.host, config.port, timeout=config.timeout)
            if config.security == "starttls":
                smtp.starttls(context=ctx)
        try:
            smtp.login(config.username, config.password)
            try:
                smtp.sendmail(from_addr, rcpts, raw)
            except smtplib.SMTPServerDisconnected:
                # The server may have accepted the message: never resend automatically.
                raise MailError("unconfirmed", transient=False) from None
            except smtplib.SMTPException:
                raise
            except OSError:  # timeout or reset while the message was on its way
                raise MailError("unconfirmed", transient=False) from None
        finally:
            # A failed QUIT cannot undo acceptance or mask an uncertain delivery.
            with contextlib.suppress(OSError):
                smtp.quit()
            with contextlib.suppress(OSError):
                smtp.close()
    except MailError:
        raise
    except smtplib.SMTPAuthenticationError as e:
        raise smtp_auth_error(e.smtp_code) from None
    except smtplib.SMTPRecipientsRefused as e:
        code = _first_code(e.recipients)
        raise MailError(f"recipients_{code}" if code else "recipients", transient=False) from None
    except smtplib.SMTPSenderRefused as e:
        raise MailError(f"sender_{e.smtp_code}", transient=False) from None
    except smtplib.SMTPResponseException as e:
        raise MailError(f"smtp_{e.smtp_code}", transient=400 <= e.smtp_code < 500) from None
    except smtplib.SMTPException:
        raise MailError("server") from None
    except OSError as e:
        raise _map_os_error(e) from None


# Replaced in tests with in-process fakes.
connector: Connector = stdlib_connector
sender: Sender = stdlib_sender
