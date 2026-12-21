"""An in-memory IMAP/SMTP server for tests and local demos (never used in production).

:class:`FakeServer` implements the same interface as the real transport
(:data:`app.modules.mail.transport.connector`, :data:`~app.modules.mail.transport.sender`
and :data:`app.modules.mail.sync.smtp_checker`); :meth:`FakeServer.install` swaps it in.
With ``SCM_MAIL_FAKE_SERVER=true`` and ``SCM_ENV`` = ``dev`` or ``test`` the app installs
one at startup, filled with a few sample messages, so the module can be tried (and the
end-to-end test can run) without a real mailbox. Any login is accepted then.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid, parsedate_to_datetime

from app.core.db import utcnow
from app.modules.mail import sync, transport
from app.modules.mail.transport import (
    AuthFailed,
    FolderStatus,
    MailError,
    RemoteFolder,
    RemoteHeader,
    ServerConfig,
)


@dataclass
class FakeMessage:
    uid: int
    raw: bytes
    flags: set[str] = field(default_factory=set)


@dataclass
class FakeFolder:
    name: str
    special: frozenset[str] = frozenset()
    uidvalidity: int = 1
    next_uid: int = 1
    messages: dict[int, FakeMessage] = field(default_factory=dict)

    def add(self, raw: bytes, flags: Sequence[str] = ()) -> int:
        uid = self.next_uid
        self.next_uid += 1
        self.messages[uid] = FakeMessage(uid, raw, set(flags))
        return uid


@dataclass
class Sent:
    config: ServerConfig
    from_addr: str
    rcpts: list[str]
    raw: bytes


class FakeServer:
    """Folders, messages and a record of what was sent. ``password`` = None accepts any
    login; ``fail`` makes every call raise that error (e.g. ``MailError("timeout")``);
    ``smtp_fail`` only the SMTP calls (e.g. ``AuthFailed(535)``). ``smtp_password``, when
    set, is the SMTP login's own password (a refused one raises ``AuthFailed(535)``)."""

    def __init__(self, password: str | None = None, smtp_password: str | None = None) -> None:
        self.password = password
        self.smtp_password = smtp_password
        self.fail: MailError | None = None
        self.smtp_fail: MailError | None = None
        self.lock = threading.RLock()
        self.folders: dict[str, FakeFolder] = {}
        self.sent: list[Sent] = []
        self.logins = 0
        self.stores: list[tuple[str, int, str, bool]] = []
        self.moves: list[tuple[str, int, str]] = []
        self.appends: list[str] = []
        for name, special in (
            ("INBOX", frozenset()),
            ("Sent", frozenset({"\\Sent"})),
            ("Archive", frozenset({"\\Archive"})),
            ("Trash", frozenset({"\\Trash"})),
            ("Drafts", frozenset({"\\Drafts"})),
        ):
            self.folders[name] = FakeFolder(name, special)

    # ---- setup -------------------------------------------------------------------------

    def add(self, folder: str, raw: bytes, flags: Sequence[str] = ()) -> int:
        with self.lock:
            return self.folders[folder].add(raw, flags)

    def renumber(self, folder: str) -> None:
        """A new UIDVALIDITY: the server renumbered the folder."""
        with self.lock:
            f = self.folders[folder]
            old = sorted(f.messages.values(), key=lambda m: m.uid)
            f.uidvalidity += 1
            f.messages = {}
            f.next_uid = 1
            for m in old:
                f.add(m.raw, sorted(m.flags))

    def install(self) -> None:
        transport.connector = self.connect
        transport.sender = self.send
        sync.smtp_checker = self.check_smtp

    @staticmethod
    def uninstall() -> None:
        transport.connector = transport.stdlib_connector
        transport.sender = transport.stdlib_sender
        sync.smtp_checker = sync.smtp_check

    # ---- transport interface -------------------------------------------------------------

    def _login(self, config: ServerConfig) -> None:
        if self.fail is not None:
            raise self.fail
        if self.password is not None and config.password != self.password:
            raise AuthFailed()

    def _smtp_login(self, config: ServerConfig) -> None:
        if self.smtp_password is None:
            self._login(config)
        elif self.fail is not None:
            raise self.fail
        elif config.password != self.smtp_password:
            raise AuthFailed(535)
        if self.smtp_fail is not None:
            raise self.smtp_fail

    def connect(self, config: ServerConfig) -> FakeImap:
        with self.lock:
            self._login(config)
            self.logins += 1
            return FakeImap(self)

    def send(self, config: ServerConfig, from_addr: str, rcpts: list[str], raw: bytes) -> None:
        with self.lock:
            self._smtp_login(config)
            self.sent.append(Sent(config, from_addr, list(rcpts), raw))

    def check_smtp(self, config: ServerConfig) -> None:
        with self.lock:
            self._smtp_login(config)


def _header_bytes(raw: bytes) -> bytes:
    for sep in (b"\r\n\r\n", b"\n\n"):
        if sep in raw:
            return raw.split(sep, 1)[0] + sep
    return raw


def _date_of(raw: bytes) -> date | None:
    from email.parser import BytesHeaderParser

    value = BytesHeaderParser().parsebytes(raw).get("Date")
    if not value:
        return None
    try:
        return parsedate_to_datetime(str(value)).date()
    except (TypeError, ValueError):
        return None


class FakeImap:
    def __init__(self, server: FakeServer) -> None:
        self.server = server
        self.current: FakeFolder | None = None

    def _folder(self) -> FakeFolder:
        if self.current is None:
            raise MailError("server", transient=False)
        return self.current

    def folders(self) -> list[RemoteFolder]:
        with self.server.lock:
            return [
                RemoteFolder(f.name, f.name, frozenset(f.special))
                for f in self.server.folders.values()
            ]

    def select(self, raw_name: str, *, readonly: bool = True) -> FolderStatus:
        with self.server.lock:
            folder = self.server.folders.get(raw_name)
            if folder is None:
                raise MailError("server", transient=False)
            self.current = folder
            return FolderStatus(folder.uidvalidity, len(folder.messages))

    def uids_since(self, min_uid: int, since: date | None) -> list[int]:
        with self.server.lock:
            out = []
            for uid, m in self._folder().messages.items():
                if uid < min_uid:
                    continue
                if since is not None:
                    d = _date_of(m.raw)
                    if d is not None and d < since:
                        continue
                out.append(uid)
            return sorted(out)

    def headers(self, uids: Sequence[int]) -> list[RemoteHeader]:
        with self.server.lock:
            msgs = self._folder().messages
            return [
                RemoteHeader(
                    u, frozenset(msgs[u].flags), len(msgs[u].raw), _header_bytes(msgs[u].raw)
                )
                for u in uids
                if u in msgs
            ]

    def flags(self, uids: Sequence[int]) -> dict[int, frozenset[str]]:
        with self.server.lock:
            msgs = self._folder().messages
            return {u: frozenset(msgs[u].flags) for u in uids if u in msgs}

    def message(self, uid: int) -> bytes | None:
        with self.server.lock:
            m = self._folder().messages.get(uid)
            return m.raw if m else None

    def store(self, uids: Sequence[int], flag: str, *, add: bool) -> None:
        with self.server.lock:
            folder = self._folder()
            for u in uids:
                m = folder.messages.get(u)
                if m is None:
                    continue
                if add:
                    m.flags.add(flag)
                else:
                    m.flags.discard(flag)
                self.server.stores.append((folder.name, u, flag, add))

    def move(self, uids: Sequence[int], dest_raw_name: str) -> None:
        with self.server.lock:
            folder = self._folder()
            dest = self.server.folders.get(dest_raw_name)
            if dest is None:
                raise MailError("server", transient=False)
            for u in uids:
                m = folder.messages.pop(u, None)
                if m is not None:
                    dest.add(m.raw, sorted(m.flags))
                    self.server.moves.append((folder.name, u, dest.name))

    def append(self, raw_name: str, raw: bytes, *, seen: bool = True) -> None:
        with self.server.lock:
            folder = self.server.folders.get(raw_name)
            if folder is None:
                raise MailError("server", transient=False)
            folder.add(raw, ["\\Seen"] if seen else [])
            self.server.appends.append(raw_name)

    def close(self) -> None:
        self.current = None


# ---- sample messages ---------------------------------------------------------------------


def make_raw(
    *,
    subject: str,
    sender: str,
    to: str,
    text: str,
    html: str | None = None,
    when: datetime | None = None,
    attachment: tuple[str, bytes, str] | None = None,
    message_id: str | None = None,
    in_reply_to: str | None = None,
) -> bytes:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = to
    msg["Date"] = format_datetime(when or utcnow())
    msg["Message-ID"] = message_id or make_msgid(domain="example.org")
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(text)
    if html is not None:
        msg.add_alternative(html, subtype="html")
    if attachment is not None:
        name, data, ctype = attachment
        maintype, subtype = ctype.split("/", 1)
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    return msg.as_bytes()


def demo_server() -> FakeServer:
    server = FakeServer()
    now = utcnow()
    server.add(
        "INBOX",
        make_raw(
            subject="Розклад зборів",
            sender="Федерація <info@federation.example.org>",
            to="club@example.org",
            text="Добрий день! Розклад зборів — див. вкладення.",
            html=(
                "<p>Добрий день!</p><p>Розклад зборів — див. <b>вкладення</b>.</p>"
                "<img src='https://tracker.example.org/pixel.png' alt='logo'>"
            ),
            when=now - timedelta(hours=3),
            attachment=("rozklad.txt", "Понеділок, середа, п'ятниця".encode(), "text/plain"),
        ),
    )
    server.add(
        "INBOX",
        make_raw(
            subject="Питання щодо тренування",
            sender="Олена Демченко <olena.demo@example.com>",
            to="club@example.org",
            text="Чи буде тренування в суботу?",
            when=now - timedelta(hours=1),
        ),
    )
    server.add(
        "Sent",
        make_raw(
            subject="Заявка на турнір",
            sender="club@example.org",
            to="info@federation.example.org",
            text="Надсилаємо заявку.",
            when=now - timedelta(days=2),
        ),
        ["\\Seen"],
    )
    return server


_installed: FakeServer | None = None


def install_demo_if_enabled() -> FakeServer | None:
    """Called at startup: install a demo fake server when allowed (dev/test only)."""
    global _installed
    from app.core.config import get_settings
    from app.modules.mail.settings import mail_env

    if not mail_env().fake_server or get_settings().env == "prod":
        return None
    if _installed is None:
        _installed = demo_server()
        _installed.install()
    return _installed
