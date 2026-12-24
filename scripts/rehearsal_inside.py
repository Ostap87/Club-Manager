"""The part of the upgrade rehearsal that runs inside one version of the application.

``scripts/upgrade_rehearsal.py`` starts this file with the source tree under test as the
current directory, so the same file drives the released version and the new one:

    cd <source tree>; python <path>/rehearsal_inside.py <command> [arguments]

Every command that touches the application first closes the network: only the loopback
address can be reached, so no job, mailbox or bot of the synthetic data can leave the
computer. ``smtp`` is a tiny mail server for the test of repeated letters; it needs no
application and also runs inside a container.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import ipaddress
import json
import os
import re
import socket
import socketserver
import sys
import threading
from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime, time, timedelta
from email import message_from_bytes, policy
from pathlib import Path
from typing import Any

ADMIN = "rehearsal.admin"
# Made-up accounts of a made-up club that lives for the length of one run.
ADMIN_PASSWORD = "Quiet-Lantern-Harbour-74"  # noqa: S105
MAIL_PASSWORD = "rehearsal-mail-password"  # noqa: S105
LETTER_TO = "letters@example.org"
SENT_TITLE = "rehearsal letter sent by the old version"
QUEUED_TITLE = "rehearsal letter queued by the old version"
CANCELLED_TITLE = "rehearsal letter cancelled in the old version"
BLOCKED_LOG = "REHEARSAL_BLOCKED_LOG"


# ---- network ------------------------------------------------------------------------------


def is_loopback(host: object) -> bool:
    if host in (None, "", "localhost", b"localhost"):
        return True
    text = host.decode(errors="replace") if isinstance(host, bytes) else str(host)
    try:
        address = ipaddress.ip_address(text.split("%")[0])
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


def close_network() -> None:
    """Refuse every connection and name lookup that is not to this computer. The refused
    host names (never what was sent) go to the file named in ``REHEARSAL_BLOCKED_LOG``."""
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex
    real_getaddrinfo, real_sendto = socket.getaddrinfo, socket.socket.sendto

    def refuse(host: object) -> OSError:
        log = os.environ.get(BLOCKED_LOG)
        if log:
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(f"{host}\n")
        return OSError("the upgrade rehearsal has no network")

    def check(address: Any) -> None:
        if isinstance(address, tuple) and not is_loopback(address[0]):
            raise refuse(address[0])

    def connect(self: socket.socket, address: Any) -> None:
        check(address)
        real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        check(address)
        return real_connect_ex(self, address)

    def sendto(self: socket.socket, data: Any, *args: Any) -> int:
        check(args[-1])
        return real_sendto(self, data, *args)

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        if not is_loopback(host):
            raise refuse(host)
        return real_getaddrinfo(host, *args, **kwargs)

    socket.socket.connect = connect  # type: ignore[method-assign,assignment]
    socket.socket.connect_ex = connect_ex  # type: ignore[method-assign,assignment]
    socket.socket.sendto = sendto  # type: ignore[method-assign,assignment]
    socket.getaddrinfo = getaddrinfo


# ---- a mail server that only writes down -----------------------------------------------------


class _SmtpHandler(socketserver.StreamRequestHandler):
    server: SmtpSink

    def _say(self, line: str) -> None:
        self.wfile.write(line.encode() + b"\r\n")

    def _line(self) -> str:
        return self.rfile.readline().decode("utf-8", "replace").rstrip("\r\n")

    def _login(self, line: str) -> bool:
        parts = line.split()
        if parts[1].upper() == "PLAIN":
            if len(parts) < 3:
                self._say("334 ")
                parts.append(self._line())
            password = base64.b64decode(parts[2]).split(b"\0")[-1]
        else:  # LOGIN
            if len(parts) < 3:
                self._say("334 VXNlcm5hbWU6")
                self._line()
            self._say("334 UGFzc3dvcmQ6")
            password = base64.b64decode(self._line())
        return password.decode() == self.server.password

    def handle(self) -> None:
        recipients: list[str] = []
        self._say("220 rehearsal")
        while line := self._line():
            verb = line.split()[0].upper()
            if verb == "EHLO":
                self._say("250-rehearsal")
                self._say("250 AUTH PLAIN LOGIN")
            elif verb == "AUTH":
                ok = self._login(line)
                self._say("235 ok" if ok else "535 wrong password")
            elif verb == "RCPT":
                recipients.append(line.partition(":")[2].split(">")[0].strip(" <"))
                self._say("250 ok")
            elif verb == "DATA":
                self._say("354 go on")
                body = b""
                while (raw := self.rfile.readline()) not in (b".\r\n", b""):
                    body += raw[1:] if raw.startswith(b"..") else raw
                self.server.write_down(recipients, body)
                recipients = []
                self._say("250 ok")
            elif verb == "QUIT":
                self._say("221 bye")
                return
            else:
                self._say("250 ok")


class SmtpSink(socketserver.ThreadingTCPServer):
    """Accepts letters on the loopback address and appends one JSON line for each."""

    daemon_threads = True

    def __init__(self, port: int, log: Path, password: str) -> None:
        super().__init__(("127.0.0.1", port), _SmtpHandler)
        self.log, self.password = log, password
        self._lock = threading.Lock()

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    def write_down(self, recipients: list[str], raw: bytes) -> None:
        message = message_from_bytes(raw, policy=policy.default)
        body = message.get_body(("plain", "html"))
        text = f"{sorted(recipients)}{body.get_content() if body else ''}"
        # The digest tells two letters of one subject from the same letter sent twice.
        digest = hashlib.sha256(text.encode()).hexdigest()[:12]
        entry = {"to": sorted(recipients), "letter": f"{message['Subject']} #{digest}"}
        with self._lock, open(self.log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")


# ---- the application --------------------------------------------------------------------------


def _load() -> Any:
    """The settings of the version in the current directory, with its modules loaded."""
    from app.core.config import get_settings
    from app.core.modules.registry import registry

    settings = get_settings()
    registry.load(settings.modules)
    return settings


def _cli(*args: str, stdin: str = "") -> None:
    from app import cli

    real_stdin, real_argv = sys.stdin, sys.argv
    sys.stdin = io.TextIOWrapper(io.BytesIO(stdin.encode()), encoding="utf-8")
    try:
        # The demo data prints passwords of its accounts: made up, but not for a log.
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(list(args))
    finally:
        sys.stdin, sys.argv = real_stdin, real_argv


def _script_directory() -> Any:
    from alembic.script import ScriptDirectory

    from app.core import migrate

    return ScriptDirectory.from_config(migrate.alembic_config(_load()))


def _applied_heads(settings: Any) -> tuple[str, ...]:
    from alembic.migration import MigrationContext
    from sqlalchemy import create_engine, pool

    engine = create_engine(settings.db_url, poolclass=pool.NullPool)
    with engine.connect() as conn:
        return tuple(MigrationContext.configure(conn).get_current_heads())


def revisions() -> dict[str, list[str]]:
    """Every revision of this version, and those the database does not have yet."""
    script = _script_directory()
    waiting = list(_applied_heads(_load()))
    applied: set[str] = set()
    while waiting:  # the applied heads with everything they come after or depend on
        name = waiting.pop()
        for revision in script.get_revisions(name):
            if revision.revision not in applied:
                applied.add(revision.revision)
                for before in (revision.down_revision, revision.dependencies):
                    waiting += [before] if isinstance(before, str) else (before or ())
    every = {r.revision for r in script.walk_revisions()}
    return {"all": sorted(every), "pending": sorted(every - applied)}


def upgrade() -> dict[str, list[str]]:
    _cli("db", "upgrade")
    return revisions()


def downgrade_to(known: Iterable[str]) -> list[str]:
    """Undo, one by one, every applied migration that is not in ``known``.

    The list is the set of revisions of the version to go back to. Only a revision nothing
    else depends on is undone at each step, so modules go before the core revisions they
    need and a module that is new as a whole goes down to its base.
    """
    from alembic import command

    from app.core import migrate

    settings = _load()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    script = _script_directory()
    keep = set(known)
    undone: list[str] = []
    while True:
        extra = sorted(set(_applied_heads(settings)) - keep)
        if not extra:
            return undone
        revision = script.get_revision(extra[0])
        down = revision.down_revision
        if isinstance(down, tuple):
            raise RuntimeError(f"{extra[0]} is a merge: go back from it by hand")
        label = sorted(revision.branch_labels)[0]
        command.downgrade(cfg, f"{label}@{down or 'base'}")
        undone.append(extra[0])


# ---- synthetic data ---------------------------------------------------------------------------

# Values for required columns whose meaning a plain made-up text would break. A table that
# is not here gets values by the types of its columns.
VALUES: dict[str, dict[str, Any]] = {
    "admin_contact_message": {"text": "Synthetic message"},
    "change_request": {"entity_type": "athlete", "action": "update"},
    "cloud_account": {"provider": "google_drive", "status": "reauth"},
    "club_option": {"key": "core.timezone", "value": "Europe/Kyiv"},
    "invitation": {"role": "coach"},
    "login_attempt": {"username": "nobody", "ip": "127.0.0.1", "success": False},
    "module_setting": {"module": "shop"},
    "notification": {"kind": "custom", "title": "Synthetic notice"},
    "notification_destination": {"kind": "email", "address": LETTER_TO, "name": "Letters"},
    "password_reset": {"ip": "127.0.0.1"},
    "report_template": {"dataset": "athletes", "name": "Synthetic report"},
    "role_grant": {"role": "coach", "resource": "message", "level": "read"},
    "tg_link_code": {"entity_type": "athlete"},
    "ui_setting": {"element": "module.shop"},
    "user_pref": {"key": "rehearsal", "value": {}},
}
# Columns that name a file in the storage, with the area of the storage and the kind.
FILES: dict[tuple[str, str], tuple[str, str]] = {
    ("athlete", "consent_doc_key"): ("consents", "pdf"),
    ("medical_certificate", "file_key"): ("medical", "pdf"),
    ("insurance_policy", "scan_key"): ("insurance", "pdf"),
    ("medical_certificate_upload", "file_key"): ("medical", "pdf"),
    ("insurance_policy_upload", "file_key"): ("insurance", "pdf"),
    ("mail_attachment", "storage_key"): ("mail", "pdf"),
    ("user_profile", "photo_key"): ("profiles", "jpg"),
    ("user_profile", "photo_thumb_key"): ("profiles", "jpg"),
    ("shop_item", "photo_key"): ("shop", "jpg"),
    ("shop_item", "photo_thumb_key"): ("shop", "jpg"),
    ("shop_photo", "photo_key"): ("shop", "jpg"),
    ("shop_photo", "photo_thumb_key"): ("shop", "jpg"),
    ("tg_message", "media_key"): ("telegram", "jpg"),
}


def synthetic_file(kind: str, n: int) -> bytes:
    """A small file of its own content each time, so a mixed-up file is noticed too."""
    if kind == "pdf":
        noise = hashlib.sha256(f"rehearsal {n}".encode()).hexdigest()
        return b"%PDF-1.4\n% synthetic " + noise.encode() + b"\n%%EOF\n"
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (64, 64), (n * 37 % 256, n * 91 % 256, 120)).save(out, "JPEG")
    return out.getvalue()


def _made_up(column: Any, n: int) -> Any:
    """A value of the type of ``column`` (the ``n``-th value asked for); the first one of
    the list when the column takes only certain words."""
    for constraint in column.table.constraints:
        words = rf"\b{column.name}\W+IN\s*\(\s*'([^']+)'"
        found = re.search(words, str(getattr(constraint, "sqltext", "")), re.IGNORECASE)
        if found:
            return found[1]
    if getattr(column.type, "enums", None):
        return column.type.enums[0]
    kind = column.type.python_type
    if kind is str:
        length = getattr(column.type, "length", None) or 40
        return f"synthetic-{n}"[-length:]
    simple: dict[type, Any] = {
        bool: True,
        object: {},  # JSON; code that expects a list can go through it as well
        date: date(2026, 1, 1) + timedelta(days=n % 300),
        datetime: datetime(2027, 1, 1, tzinfo=UTC) + timedelta(hours=n),
        time: time(10, 0),
        bytes: b"synthetic",
    }
    return simple[kind] if kind in simple else kind(1)


def fill_empty_tables(session: Any) -> tuple[list[str], dict[str, str]]:
    """One row in every table that has none, parents first. Returns the filled tables and,
    for a table that could not be filled, the kind of the error."""
    from sqlalchemy import func, select
    from sqlalchemy.exc import SQLAlchemyError

    from app.core.db import Base

    filled: list[str] = []
    failed: dict[str, str] = {}
    n = 0
    for table in Base.metadata.sorted_tables:
        if session.scalar(select(func.count()).select_from(table)):
            continue
        values: dict[str, Any] = {}
        fixed = VALUES.get(table.name, {})
        try:
            for column in table.columns:
                n += 1
                has_default = column.default is not None or column.server_default is not None
                if column.name in fixed:
                    values[column.name] = fixed[column.name]
                elif column.foreign_keys and not column.nullable:
                    parent = next(iter(column.foreign_keys)).column
                    values[column.name] = session.scalar(select(parent).limit(1))
                elif not column.nullable and not has_default:
                    values[column.name] = _made_up(column, n)
            with session.begin_nested():
                session.execute(table.insert().values(**values))
        except (SQLAlchemyError, NotImplementedError, TypeError, ValueError) as e:
            failed[table.name] = type(e).__name__
        else:
            filled.append(table.name)
    session.commit()
    return filled, failed


# Tables whose first row is the one to complete; elsewhere it is the last. The last rule is
# the one the test of the letters needs as it is.
FIRST_ROW = ("reminder_rule",)
# A row is marked as deleted only where others of its kind stay.
DELETED = ("deleted_at", "deleted_by")
ROWS_TO_DELETE_ONE = 3


def fill_empty_columns(session: Any, known: dict[str, list[str]] | None = None) -> list[str]:
    """A value in one row of every column that has none: what is empty everywhere could be
    lost without a trace. ``known`` names columns to leave alone. Returns the columns that
    still have no value (a constraint refused it, or see ``ROWS_TO_DELETE_ONE``)."""
    from sqlalchemy import func, select, update
    from sqlalchemy.exc import SQLAlchemyError

    from app.core.db import Base

    left: list[str] = []
    n = 0
    for table in Base.metadata.sorted_tables:
        keys = list(table.primary_key.columns)
        order = keys if table.name in FIRST_ROW else [key.desc() for key in keys]
        chosen = select(*keys).order_by(*order).limit(1)
        if table.name == "notification_delivery":
            # Not one of the two letters of the test: those have to stay fit to be sent.
            chosen = chosen.where(table.c.status == "cancelled")
        row = session.execute(chosen).first()
        if row is None:
            continue
        # An UPDATE would also set these by itself (``updated_at``): a changed old value.
        kept = {c.name: c for c in table.columns if c.onupdate is not None}
        total = session.scalar(select(func.count()).select_from(table))
        for column in table.columns:
            if known is not None and column.name in known.get(table.name, ()):
                continue
            # Asked in SQL: a JSON column would read an empty value as "null".
            if session.scalar(select(func.count(column))):
                continue
            n += 1
            value = VALUES.get(table.name, {}).get(column.name)
            try:
                if column.foreign_keys:
                    parent = next(iter(column.foreign_keys)).column
                    value = session.scalar(select(parent).limit(1))
                elif value is None:
                    value = _made_up(column, n)
                if value is None or (column.name in DELETED and total < ROWS_TO_DELETE_ONE):
                    raise ValueError
                where = [key == part for key, part in zip(keys, row, strict=True)]
                with session.begin_nested():
                    values = {**kept, column.name: value}
                    session.execute(update(table).where(*where).values(values))
            except (SQLAlchemyError, NotImplementedError, TypeError, ValueError):
                left.append(f"{table.name}.{column.name}")
    session.commit()
    return left


def _attach_files(session: Any, club_id: str) -> int:
    from sqlalchemy import select, update

    from app.core.db import Base
    from app.core.storage import current_storage, new_key

    n = 0
    for (table_name, column_name), (area, kind) in FILES.items():
        table = Base.metadata.tables.get(table_name)
        if table is None:  # a table that the old version does not have yet
            continue
        for row_id in session.scalars(select(table.c.id).order_by(table.c.id).limit(3)).all():
            n += 1
            key = new_key(club_id, area, kind)
            current_storage().put(key, synthetic_file(kind, n))
            session.execute(update(table).where(table.c.id == row_id).values({column_name: key}))
    session.commit()
    return n


def _mail_and_rule(session: Any, club_id: str, secret: str, smtp_port: int) -> None:
    """The club's own mail (its password sealed by the application) and a reminder rule
    that is due today for one address."""
    from app.core.clock import club_today
    from app.modules.notifications.models import (
        ClubMail,
        NotificationDestination,
        ReminderRule,
        RuleKind,
    )
    from app.modules.notifications.outgoing import seal

    destination = NotificationDestination(
        club_id=club_id, name="Letters", kind="email", address=LETTER_TO
    )
    session.add(destination)
    session.add(
        ClubMail(
            club_id=club_id,
            preset="custom",
            host="127.0.0.1",
            port=smtp_port,
            security="none",
            address="club@example.org",
            password_sealed=seal(MAIL_PASSWORD, secret),
            password_length=len(MAIL_PASSWORD),
        )
    )
    session.flush()
    session.add(
        ReminderRule(
            club_id=club_id,
            name="Rehearsal",
            kind=RuleKind.CUSTOM.value,
            send_time="00:00",
            custom_text=SENT_TITLE,
            custom_date=club_today(session, club_id),
            destination_ids=[destination.id],
        )
    )
    session.commit()


def _queue_letter(
    session: Any, club_id: str, title: str = QUEUED_TITLE, status: str = "queued"
) -> None:
    from app.modules.notifications.models import Delivery

    session.add(
        Delivery(
            club_id=club_id,
            kind="custom",
            channel="email",
            recipient=LETTER_TO,
            title=title,
            status=status,
            dedup_key=hashlib.sha256(title.encode()).hexdigest(),
        )
    )
    session.commit()


@contextlib.contextmanager
def _session(settings: Any) -> Iterator[Any]:
    from app.core.db import get_db, init_db
    from app.core.storage import configure_storage

    init_db(settings.db_url)
    configure_storage(settings)
    with get_db().session() as session:
        yield session


def build(count: int, smtp_port: int) -> dict[str, Any]:
    """A whole ``data/`` of this version: accounts, demo data, a row in every table, files,
    a letter already sent, a letter still in the queue, and a backup of it all."""
    settings = _load()
    _cli("db", "upgrade")
    _cli(
        *("create-admin", "--username", ADMIN, "--display-name", "Rehearsal Admin"),
        *("--email", "admin@example.org", "--club-name", "Rehearsal", "--password-stdin"),
        stdin=ADMIN_PASSWORD + "\n",
    )
    _cli("seed-demo", "--count", str(count))

    from sqlalchemy import select

    from app.core.models import Club

    with _session(settings) as session:
        club_id = session.scalar(select(Club.id))
        _mail_and_rule(session, club_id, settings.resolved_secret_key(), smtp_port)
    _cli("jobs", "run", "notifications.daily_scan")
    _cli("jobs", "run", "notifications.dispatch")
    with _session(settings) as session:
        filled, failed = fill_empty_tables(session)
        files = _attach_files(session, club_id)
        _queue_letter(session, club_id, CANCELLED_TITLE, "cancelled")
        empty = fill_empty_columns(session)
        _queue_letter(session, club_id)
    _cli("backup", "create")
    return {
        "filled": filled,
        "failed": failed,
        "files": files,
        "empty": empty,
        "revisions": revisions()["all"],
    }


def fill(known: dict[str, list[str]]) -> dict[str, Any]:
    """Use what this version adds to the ``known`` tables and columns of the old one."""
    with _session(_load()) as session:
        filled, failed = fill_empty_tables(session)
        empty = fill_empty_columns(session, known)
    return {"filled": filled, "failed": failed, "empty": empty}


def run_jobs(only: list[str]) -> dict[str, list[str]]:
    """Every scheduled job of this version once (or ``only`` those), as after a start."""
    from app.core import jobs
    from app.core.modules.registry import registry

    _load()
    done: list[str] = []
    failed: list[str] = []
    for job_id in only or [job.id for job in jobs.collect_jobs(registry)]:
        try:
            _cli("jobs", "run", job_id)
        except SystemExit:
            failed.append(job_id)
        else:
            done.append(job_id)
    return {"done": done, "failed": failed}


def main(argv: list[str]) -> int:
    command, *args = argv
    if command == "smtp":
        sink = SmtpSink(int(args[0]), Path(args[1]), args[2])
        print("listening", flush=True)
        sink.serve_forever()
        return 0
    sys.path.insert(0, os.getcwd())
    close_network()
    if command == "cli":
        # Several commands in one process: ``cli backup list -- db upgrade``.
        while args:
            end = args.index("--") if "--" in args else len(args)
            _cli(*args[:end])
            args = args[end + 1 :]
        return 0
    if command == "serve":
        import uvicorn

        uvicorn.run(
            "app.main:create_app",
            factory=True,
            host="127.0.0.1",
            port=int(args[0]),
            log_level="warning",
        )
        return 0
    results: dict[str, Any] = {
        "build": lambda: build(int(args[0]), int(args[1])),
        "fill": lambda: fill(json.loads(Path(args[0]).read_text("utf-8"))),
        "jobs": lambda: run_jobs(args),
        "upgrade": upgrade,
        "downgrade": lambda: downgrade_to(json.loads(Path(args[0]).read_text("utf-8"))),
    }
    # The last line of the output is the result; what the application prints comes before.
    print(json.dumps(results[command]()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
