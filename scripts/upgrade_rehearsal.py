"""Rehearse an upgrade from a released version on a made-up ``data/`` folder.

    python scripts/upgrade_rehearsal.py [--old-ref v1.2.1] [--report rehearsal.md]

The released version itself (a detached worktree of its tag, by default next to this
checkout with ``-old`` in the name) makes the data: accounts, demo data, at least one row
in every table, photos and documents, a letter already sent and one still in the queue,
and a backup. Then, each on its own copy:

- upgrade: no row, value or file of the old version is lost or changed;
- downgrade: exactly the old rows and the old tables are back;
- downgrade after the new version was used: the old rows are still there, the old version
  starts and shows its pages;
- the backup of the old version restored into the new one, and into the old one over an
  upgraded folder (the documented way back);
- the new version starts, is healthy, shows its pages and files, and does so again after
  it was killed;
- every scheduled job three times, as after restarts: no letter goes out twice.

SQLite's ``integrity_check`` and ``foreign_key_check`` run on every result. Nothing leaves
the computer (see ``rehearsal_inside.py``) and only a new, empty work folder is written.
A migration that changes old values on purpose is named with ``--allow-change
table.column``, one that adds rows to an old table with ``--allow-new-rows table``.
The image is checked by ``docker_rehearsal.py`` with the data of ``--work``.
See docs/release-checklist.md, "Upgrade rehearsal".
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import rehearsal_inside as inside

ROOT = Path(__file__).resolve().parents[1]
INSIDE = Path(inside.__file__).resolve()
DB = "scm.db"
VERSION_TABLE = "alembic_version"
# What differs between the addresses of two pages of one kind: an id, a date, a number.
VARIABLE = re.compile(r"\b(?:[0-9A-HJKMNP-TV-Z]{26}|\d{4}-\d\d-\d\d|\d+)\b")
LINK = re.compile(r'href="(/[^"#]*)')
# Links that end the session or only send the browser elsewhere.
SKIPPED_LINKS = ("/static/", "/logout", "/healthz")
MAX_PAGES = 250
# A restore is itself written into the change log of the restored data.
RESTORE_WRITES = ("audit_log",)

Row = dict[str, Any]
Rows = dict[tuple[Any, ...], Row]


class RehearsalError(Exception):
    """The rehearsal itself could not go on (not a failed check)."""


# ---- what a data folder holds ----------------------------------------------------------


@dataclass(frozen=True)
class Snapshot:
    """Every row of every table by its key, and the shape of the tables."""

    rows: dict[str, Rows]
    shape: dict[str, frozenset[Any]]
    revisions: frozenset[str]

    @property
    def total(self) -> int:
        return sum(len(rows) for rows in self.rows.values())


def _connect(db: Path) -> sqlite3.Connection:
    if not db.is_file():  # sqlite3 would quietly make an empty one
        raise RehearsalError(f"no database at {db}")
    return sqlite3.connect(db)


def _shape(conn: sqlite3.Connection, table: str) -> frozenset[Any]:
    """Columns, indexes and references of a table, whatever their order."""
    parts: set[Any] = set()
    for _cid, name, kind, notnull, default, pk in conn.execute(f'PRAGMA table_info("{table}")'):
        parts.add(("column", name, kind.upper(), notnull, default, pk))
    for _seq, name, unique, origin, partial in conn.execute(f'PRAGMA index_list("{table}")'):
        columns = tuple(r[2] for r in conn.execute(f'PRAGMA index_info("{name}")'))
        shown = "" if name.startswith("sqlite_autoindex") else name
        parts.add(("index", shown, unique, origin, partial, columns))
    references: dict[int, list[Any]] = {}
    for fk in conn.execute(f'PRAGMA foreign_key_list("{table}")'):
        references.setdefault(fk[0], [fk[2], *fk[5:7]]).append((fk[3], fk[4]))
    parts.update(("reference", *map(str, reference)) for reference in references.values())
    return frozenset(parts)


def snapshot(db: Path) -> Snapshot:
    rows: dict[str, Rows] = {}
    shape: dict[str, frozenset[Any]] = {}
    with closing(_connect(db)) as conn:
        names = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        revisions = frozenset(r[0] for r in conn.execute("SELECT version_num FROM alembic_version"))
        for table in names:
            if table == VERSION_TABLE:
                continue
            shape[table] = _shape(conn, table)
            info = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
            columns = [c[1] for c in info]
            key = [c[1] for c in sorted(info, key=lambda c: c[5]) if c[5]] or columns
            found: Rows = {}
            for values in conn.execute(f'SELECT * FROM "{table}"'):  # noqa: S608
                row = dict(zip(columns, values, strict=True))
                found[tuple(row[k] for k in key)] = row
            rows[table] = found
    return Snapshot(rows, shape, revisions)


def compare_rows(
    old: Snapshot,
    new: Snapshot,
    *,
    allow_changes: Collection[str] = (),
    allow_new_rows: Collection[str] = (),
) -> list[str]:
    """What happened to the old rows: one line for each table (and column) with a loss, a
    change or an unexpected new row. Counts and names only, never a value. Tables and
    columns only the new version has are not a difference."""
    problems: list[str] = []
    for table, before in sorted(old.rows.items()):
        if table not in new.rows:
            problems.append(f"{table}: the table is gone")
            continue
        after = new.rows[table]
        lost = len(before.keys() - after.keys())
        added = len(after.keys() - before.keys())
        if lost:
            problems.append(f"{table}: {lost} of {len(before)} rows lost")
        if added and table not in allow_new_rows:
            problems.append(f"{table}: {added} new rows")
        changed: Counter[str] = Counter()
        for key in before.keys() & after.keys():
            for column, value in before[key].items():
                now = after[key].get(column, _GONE)
                if now is _GONE or (type(now), now) != (type(value), value):
                    changed[column] += 1
        problems += [
            f"{table}.{column}: {n} values changed or gone"
            for column, n in sorted(changed.items())
            if f"{table}.{column}" not in allow_changes
        ]
    return problems


_GONE = object()


def compare_shape(old: Snapshot, new: Snapshot) -> list[str]:
    """The tables, columns, indexes and references that are not the same in both."""
    problems = [f"{t}: table left behind" for t in sorted(new.shape.keys() - old.shape.keys())]
    problems += [f"{t}: table missing" for t in sorted(old.shape.keys() - new.shape.keys())]
    for table in sorted(old.shape.keys() & new.shape.keys()):
        for sign, parts in (
            ("missing", old.shape[table] - new.shape[table]),
            ("left behind", new.shape[table] - old.shape[table]),
        ):
            problems += [f"{table}: {p[0]} {p[1] or p[-1]} {sign}" for p in sorted(parts, key=str)]
    return problems


def sqlite_problems(db: Path) -> list[str]:
    with closing(_connect(db)) as conn:
        found = [f"integrity_check: {r[0]}" for r in conn.execute("PRAGMA integrity_check")]
        found = [] if found == ["integrity_check: ok"] else found
        broken = Counter((r[0], r[2]) for r in conn.execute("PRAGMA foreign_key_check"))
    return found + [f"foreign_key_check: {a} -> {b}: {n}" for (a, b), n in sorted(broken.items())]


def checksums(folder: Path) -> dict[str, str]:
    return {
        p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def compare_files(old: Mapping[str, str], new: Mapping[str, str]) -> list[str]:
    problems = []
    for what, n in (
        ("lost", len(old.keys() - new.keys())),
        ("added", len(new.keys() - old.keys())),
        ("changed", sum(old[k] != new[k] for k in old.keys() & new.keys())),
    ):
        if n:
            problems.append(f"uploads: {n} files {what}")
    return problems


def missing_files(shot: Snapshot, files: Collection[str]) -> list[str]:
    """Files a row names (see ``inside.FILES``) that are not in the uploads."""
    named = [*inside.FILES, ("athlete", "photo_key"), ("athlete", "photo_thumb_key")]
    problems = []
    for table, column in named:
        keys = [r.get(column) for r in shot.rows.get(table, {}).values() if r.get(column)]
        if not keys:
            problems.append(f"{table}.{column}: no file to check")
        elif lost := sum(k not in files for k in keys):
            problems.append(f"{table}.{column}: {lost} files missing")
    return problems


def letter_problems(rounds: list[list[str]]) -> list[str]:
    """``rounds[0]`` are the subjects the old version sent, the others those of each start
    of the new one. The sent letter never again, the queued one exactly once, and nothing
    at all after the first round: a later one has no news to tell."""
    problems = []
    everything = [subject for letters in rounds for subject in letters]
    for title in (inside.SENT_TITLE, inside.QUEUED_TITLE):
        if (n := everything.count(title)) != 1:
            problems.append(f"{title!r}: sent {n} times")
    if inside.SENT_TITLE not in rounds[0]:
        problems.append("the old version sent no letter: nothing was tested")
    for n, letters in enumerate(rounds[2:], start=2):
        if letters:
            problems.append(f"start {n} sent {len(letters)} letters again")
    return problems


# ---- running a version ----------------------------------------------------------


def child_env(data: Path, base: Mapping[str, str], **extra: str) -> dict[str, str]:
    """The environment of a version under test: none of the ``SCM_*`` settings of whoever
    runs the rehearsal (a real bot, a real mailbox, a real database) gets in."""
    env = {k: v for k, v in base.items() if not k.upper().startswith("SCM_")}
    env |= {
        "SCM_ENV": "prod",
        "SCM_DATA_DIR": str(data),
        "SCM_COOKIE_SECURE": "false",
        "SCM_BACKUP_ENABLED": "false",
        "SCM_STORAGE_MIN_FREE_MB": "0",
        "SCM_NOTIFY_DRY_RUN": "true",
        "PYTHONUTF8": "1",
        # Compiled files: shared by the starts of a run, never written into a source tree.
        "PYTHONPYCACHEPREFIX": str(data.parent / "pycache"),
    }
    return env | extra


@dataclass
class Version:
    """A source tree and the logs of what was run in it."""

    tree: Path
    logs: Path
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        if not (self.tree / "app" / "cli.py").is_file():
            raise RehearsalError(f"{self.tree} is not a source tree of the application")
        if (self.tree / ".env").exists():
            raise RehearsalError(f"{self.tree / '.env'} would reach the rehearsal: move it away")

    def start(self, data: Path, log: Path, *args: str, **env: str) -> subprocess.Popen[bytes]:
        blocked = str(self.logs / "blocked-hosts.txt")
        with open(log, "wb") as out:
            return subprocess.Popen(  # noqa: S603
                [sys.executable, str(INSIDE), *args],
                cwd=self.tree,
                env=child_env(data, os.environ, **{inside.BLOCKED_LOG: blocked}, **env),
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
            )

    def run(self, data: Path, *args: str, **env: str) -> str:
        """Run one command to its end; its output. The full log stays in the work folder."""
        with self._lock:
            n = len(list(self.logs.glob("*.log"))) + 1
            log = self.logs / f"{n:02}-{data.name}-{args[0]}.log"
            log.touch()
        code = self.start(data, log, *args, **env).wait(timeout=900)
        output = log.read_text(encoding="utf-8", errors="replace")
        if code:
            last = output.strip().splitlines()[-1:] or ["no output"]
            raise RehearsalError(f"{' '.join(args)}: exit code {code}: {last[0][:300]} ({log})")
        return output

    def result(self, data: Path, *args: str, **env: str) -> Any:
        return json.loads(self.run(data, *args, **env).strip().splitlines()[-1])


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@contextlib.contextmanager
def server(version: Version, data: Path) -> Iterator[Any]:
    """The web server of ``version`` on ``data``; an httpx client for it. Leaving kills it
    without a warning, like a power cut."""
    import httpx

    port = free_port()
    log = version.logs / f"server-{data.name}-{port}.log"
    process = version.start(data, log, "serve", str(port))
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}", timeout=60, trust_env=False
        ) as client:
            deadline = time.monotonic() + 120
            while True:
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RehearsalError(f"the server did not start ({log})")
                with contextlib.suppress(httpx.TransportError):
                    if client.get("/healthz").json() == {"status": "ok"}:
                        break
                time.sleep(0.3)
            yield client
    finally:
        process.kill()
        process.wait()


def sign_in(client: Any) -> None:
    form = client.get("/login").text
    token = re.search(r'name="csrf_token" value="([^"]+)"', form)
    if token is None:
        raise RehearsalError("no form on the sign-in page")
    answer = client.post(
        "/login",
        data={
            "csrf_token": token[1],
            "username": inside.ADMIN,
            "password": inside.ADMIN_PASSWORD,
        },
    )
    if answer.status_code != 303 or client.get("/").status_code != 200:
        raise RehearsalError(f"the administrator cannot sign in ({answer.status_code})")


def crawl(client: Any) -> tuple[int, list[str]]:
    """Follow the links from the home page, one page of each kind; the number of pages and
    those that failed (by their address without ids)."""
    seen: set[str] = set()
    waiting, problems, pages = ["/"], [], 0
    while waiting and pages < MAX_PAGES:
        url = waiting.pop(0)
        kind = VARIABLE.sub("*", url.partition("?")[0])
        if kind in seen or kind.startswith(SKIPPED_LINKS):
            continue
        seen.add(kind)
        pages += 1
        answer = client.get(url)
        if answer.status_code >= 500:
            problems.append(f"{kind}: {answer.status_code}")
        elif answer.headers.get("content-type", "").startswith("text/html"):
            waiting += [link.replace("&amp;", "&") for link in LINK.findall(answer.text)]
    if pages == MAX_PAGES:
        problems.append(f"stopped after {pages} kinds of pages: raise MAX_PAGES")
    return pages, problems


def served_files(client: Any, shot: Snapshot, uploads: Path) -> list[str]:
    """A photo and a document through the web server, byte for byte."""
    problems = []
    for table, column, url in (
        ("athlete", "photo_key", "/athletes/{id}/photo"),
        ("medical_certificate", "file_key", "/medical/{id}/file"),
        ("insurance_policy", "scan_key", "/athletes/{athlete_id}/insurance/{id}/scan"),
    ):
        row = next((r for r in shot.rows[table].values() if r[column]), None)
        if row is None:
            problems.append(f"{table}: no file")
            continue
        answer = client.get(url.format(**row))
        if answer.status_code != 200 or answer.content != (uploads / row[column]).read_bytes():
            problems.append(f"{table}: the served file differs ({answer.status_code})")
    return problems


# ---- the report ----------------------------------------------------------


@dataclass
class Report:
    checks: list[tuple[str, str, bool, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def check(self, part: str, name: str, problems: list[str], detail: str = "") -> None:
        ok = not problems
        text = detail if ok else "; ".join(problems[:12])
        if len(problems) > 12:
            text += f"; and {len(problems) - 12} more"
        with self._lock:
            self.checks.append((part, name, ok, text))
            print(f"{'ok  ' if ok else 'FAIL'} {part}: {name}{f' ({text})' if text else ''}")
            sys.stdout.flush()

    @property
    def ok(self) -> bool:
        return bool(self.checks) and all(c[2] for c in self.checks)

    def markdown(self, title: str) -> str:
        lines = [f"# {title}", "", f"Result: **{'pass' if self.ok else 'FAIL'}**", ""]
        lines += [f"- {note}" for note in self.notes]
        lines += ["", "| Part | Check | Result | Detail |", "|---|---|---|---|"]
        for part, name, ok, text in sorted(self.checks, key=lambda c: c[0]):
            shown = text.replace("|", "\\|")
            lines.append(f"| {part} | {name} | {'pass' if ok else '**FAIL**'} | {shown} |")
        return "\n".join(lines) + "\n"


# ---- the rehearsal ----------------------------------------------------------


@dataclass
class Rehearsal:
    old: Version
    new: Version
    work: Path
    count: int
    allow_changes: Collection[str]
    allow_new_rows: Collection[str]
    parallel: int = 3
    report: Report = field(default_factory=Report)

    def copy(self, source: str, name: str) -> Path:
        return Path(shutil.copytree(self.work / source, self.work / name))

    def compare(
        self, part: str, before: Snapshot, data: Path, also_new: Collection[str] = ()
    ) -> Snapshot:
        """The checks every result gets: the rows, the files, SQLite's own two."""
        after = snapshot(data / DB)
        problems = compare_rows(
            before,
            after,
            allow_changes=self.allow_changes,
            allow_new_rows=(*self.allow_new_rows, *also_new),
        )
        detail = f"{before.total} rows in {len(before.rows)} tables"
        self.report.check(part, "old rows and values kept", problems, detail)
        files = checksums(data / "uploads")
        problems = compare_files(self.files, files) + missing_files(after, files)
        self.report.check(part, "photos and documents, SHA-256", problems, f"{len(files)} files")
        self.report.check(part, "integrity_check, foreign_key_check", sqlite_problems(data / DB))
        return after

    def pages(self, part: str, version: Version, data: Path, shot: Snapshot) -> None:
        with server(version, data) as client:
            sign_in(client)
            found, problems = crawl(client)
            if found < 20:
                problems.append(f"only {found} pages found")
            problems += served_files(client, shot, data / "uploads")
        self.report.check(part, "health, sign-in, pages, files", problems, f"{found} pages")

    def build(self) -> None:
        data = self.work / "old"
        self.letters = self.work / "letters.jsonl"
        self.letters.touch()
        self.sink = inside.SmtpSink(0, self.letters, inside.MAIL_PASSWORD)
        threading.Thread(target=self.sink.serve_forever, daemon=True).start()
        made = self.old.result(
            data, "build", str(self.count), str(self.sink.port), SCM_NOTIFY_DRY_RUN="false"
        )
        self.known: list[str] = made["revisions"]
        self.before = snapshot(data / DB)
        self.files = checksums(data / "uploads")
        empty = [table for table, rows in self.before.rows.items() if not rows]
        problems = [f"{t}: {why}" for t, why in made["failed"].items()]
        problems += [f"{t}: empty" for t in empty] + sqlite_problems(data / DB)
        detail = f"{self.before.total} rows in {len(self.before.rows)} tables, "
        detail += f"{len(self.files)} files"
        self.report.check("1 old data", "every table has a row", problems, detail)
        self.backup = next((data / "backups").glob("scm-backup-*.zip"))
        with zipfile.ZipFile(self.backup) as zf:
            zf.extract(DB, self.work / "backup")
        self.in_backup = snapshot(self.work / "backup" / DB)

    def upgrade(self) -> None:
        part = "2 upgrade"
        data = self.copy("old", "up")
        found = self.new.result(data, "upgrade")
        self.after = self.compare(part, self.before, data)
        applied = sorted(set(found["all"]) - set(self.known))
        problems = [f"not applied: {name}" for name in found["pending"]]
        self.report.check(part, "all migrations applied", problems, f"{len(applied)} new")
        self.report.notes.append(f"New migrations: {', '.join(applied) or 'none'}")

    def downgrade(self) -> None:
        part = "3 downgrade"
        data = self.copy("up", "down")
        self._go_back(data)
        after = self.compare(part, self.before, data)
        problems = compare_shape(self.before, after)
        if after.revisions != self.before.revisions:
            problems.append("alembic_version differs")
        self.report.check(part, "tables, columns, indexes as before", problems)

    def _go_back(self, data: Path) -> None:
        known = self.work / f"known-{data.name}.json"
        known.write_text(json.dumps(self.known), encoding="utf-8")
        self.new.run(data, "downgrade", str(known))

    def downgrade_used(self) -> None:
        part = "4 downgrade after use"
        data = self.copy("up", "used")
        made = self.new.result(data, "fill")
        self.report.check(
            part,
            "a row in every new table first",
            [f"{t}: {why}" for t, why in made["failed"].items()],
            f"{len(made['filled'])} new tables",
        )
        self._go_back(data)
        after = self.compare(part, self.before, data)
        self.old.run(data, "cli", "db", "upgrade")
        self.pages(part, self.old, data, after)

    def restore(self) -> None:
        part = "5 restore old backup in new version"
        data = self.work / "restored"
        data.mkdir()
        self._restore(self.new, data)
        self.compare(part, self.in_backup, data, also_new=RESTORE_WRITES)

    def _restore(self, version: Version, data: Path) -> None:
        restore = ("backup", "restore", str(self.backup), "--yes")
        version.run(data, "cli", *restore, "--", "db", "upgrade")

    def roll_back(self) -> None:
        part = "6 old version restores its backup"
        data = self.copy("up", "rolled-back")
        self._restore(self.old, data)
        after = self.compare(part, self.in_backup, data, also_new=RESTORE_WRITES)
        problems = compare_shape(self.before, after)
        self.report.check(part, "tables, columns, indexes as before", problems)

    def serve(self) -> None:
        part = "7 new version runs"
        data = self.copy("up", "served")
        self.pages(part, self.new, data, self.after)
        with server(self.new, data) as client:  # the first one was killed
            sign_in(client)
        self.report.check(part, "starts again after a kill", sqlite_problems(data / DB))

    def no_repeats(self) -> None:
        part = "8 letters"
        data = self.copy("up", "letters")
        rounds = [self._subjects()]
        failed: list[str] = []
        for _start in range(3):
            done = self.new.result(data, "jobs", SCM_NOTIFY_DRY_RUN="false")
            failed += [f"job {j} failed" for j in done["failed"] if f"job {j} failed" not in failed]
            rounds.append(self._subjects()[sum(map(len, rounds)) :])
        self.report.check(part, "every job runs", failed, f"{len(done['done'])} jobs, 3 times")
        detail = f"by the old version {len(rounds[0])}, by the new one "
        detail += " + ".join(str(len(r)) for r in rounds[1:])
        self.report.check(part, "no letter repeated", letter_problems(rounds), detail)

    def _subjects(self) -> list[str]:
        lines = self.letters.read_text(encoding="utf-8").splitlines()
        return [str(json.loads(line)["subject"]) for line in lines]

    def run(self) -> None:
        self.build()
        self.upgrade()
        parts: list[Callable[[], None]] = [
            self.serve,
            self.downgrade_used,
            self.no_repeats,
            self.roll_back,
            self.restore,
            self.downgrade,
        ]

        def guarded(part: Callable[[], None]) -> None:
            try:
                part()
            except Exception as e:  # the other parts still have something to say
                self.report.check(part.__name__, "ran to its end", [f"{type(e).__name__}: {e}"])

        with ThreadPoolExecutor(max_workers=self.parallel) as pool:
            list(pool.map(guarded, parts))
        self.sink.shutdown()
        blocked = self.new.logs / "blocked-hosts.txt"
        hosts = sorted(set(blocked.read_text("utf-8").split())) if blocked.exists() else []
        self.report.notes.append(f"Refused connections to: {', '.join(hosts) or 'none tried'}")


# ---- the command ----------------------------------------------------------


def git(*args: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["git", "-C", str(ROOT), *args],  # noqa: S607
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if done.returncode:
        raise RehearsalError(f"git {args[0]}: {done.stderr.strip()[:300]}")
    return done.stdout.strip()


def old_tree(path: Path, ref: str) -> Path:
    """The source of ``ref`` in ``path``: made when missing, refused when it is another
    commit or was edited (the released version is what the test is about)."""
    commit = git("rev-parse", f"{ref}^{{commit}}")
    if not path.exists():
        git("worktree", "add", "--detach", str(path), commit)
    found = git("-C", str(path), "rev-parse", "HEAD")
    if found != commit:
        raise RehearsalError(f"{path} is at {found[:8]}, not at {ref} ({commit[:8]})")
    if git("-C", str(path), "status", "--porcelain"):
        raise RehearsalError(f"{path} has local changes")
    return path


def work_folder(path: Path | None) -> Path:
    """A new folder for the made-up data. An existing one is taken only when empty, so no
    real ``data/`` can ever be the place the rehearsal works in."""
    if path is None:
        return Path(tempfile.mkdtemp(prefix="scm-rehearsal-"))
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise RehearsalError(f"{path} is not empty: name a new folder")
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Rehearse the upgrade from a released version on made-up data."
    )
    parser.add_argument("--old-ref", default="v1.2.1", help="released version (tag)")
    parser.add_argument("--old-tree", type=Path, help="its worktree (made when missing)")
    parser.add_argument("--work", type=Path, help="new folder to work in, kept afterwards")
    parser.add_argument("--count", type=int, default=12, help="athletes in the demo data")
    parser.add_argument("--parallel", type=int, default=3, help="parts at once (1: least memory)")
    parser.add_argument("--report", type=Path, help="write the result as Markdown")
    parser.add_argument("--allow-change", action="append", default=[], metavar="TABLE.COLUMN")
    parser.add_argument("--allow-new-rows", action="append", default=[], metavar="TABLE")
    args = parser.parse_args(argv)
    started = time.monotonic()
    rehearsal = None
    try:
        tree = old_tree(args.old_tree or ROOT.with_name(ROOT.name + "-old"), args.old_ref)
        work = work_folder(args.work)
        logs = work / "logs"
        logs.mkdir()
        rehearsal = Rehearsal(
            Version(tree, logs),
            Version(ROOT, logs),
            work,
            args.count,
            args.allow_change,
            args.allow_new_rows,
            args.parallel,
        )
        dirty = " with local changes" if git("status", "--porcelain") else ""
        head = git("rev-parse", "--short=8", "HEAD")
        rehearsal.report.notes.append(f"From {args.old_ref} to {head}{dirty}")
        for allowed in (*args.allow_change, *args.allow_new_rows):
            rehearsal.report.notes.append(f"Allowed on purpose: {allowed}")
        rehearsal.run()
    except RehearsalError as e:
        print(f"FAIL {e}", file=sys.stderr)
        return 2
    report = rehearsal.report
    report.notes.append(f"Took {time.monotonic() - started:.0f} s")
    if args.report:
        title = f"Upgrade rehearsal from {args.old_ref}"
        args.report.write_text(report.markdown(title), encoding="utf-8")
    print("\n".join(report.notes))
    print("PASS" if report.ok else "FAIL")
    if args.work is None and report.ok:
        shutil.rmtree(work, ignore_errors=True)
    else:
        print(f"Data and logs: {work}")
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
