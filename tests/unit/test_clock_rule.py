"""The rule of the club's clock (``app/core/clock.py``), held by the source itself.

Which day it is, and what time, is the club's and never the server's. So nothing under
``app/`` reads the system clock on its own: ``date.today()``, ``datetime.now()``,
``datetime.today()``, ``datetime.utcnow()`` and ``time.localtime()`` are found here and
refused unless the place is on ``ALLOWED`` with a reason. A moment that is stored or
compared comes from ``app.core.db.utcnow()``; "today" and the wall clock come from the
club (``ctx.today()``, ``page.today()``, ``club_today(session, club_id)``).

To add an entry: the file (or a directory, with a trailing slash), the function that
reads the clock, and why the club's clock or ``utcnow()`` cannot serve there. An entry
that no longer matches anything fails too, so the list does not outlive its reasons.

The tests keep the same rule (``TESTS_ALLOWED``). A test that builds its dates from the
machine's ``date.today()`` disagrees with the application for some hours around midnight
wherever the machine is not in the club's zone, and whenever the run itself crosses
midnight: "today" of a test is ``tests.conftest.club_day()``, a stored moment is
``app.core.db.utcnow()``.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "app"
TESTS = ROOT / "tests"


@dataclass(frozen=True)
class Allowed:
    path: str  # relative to the repository; a directory ends with "/", "*" is a wildcard
    function: str  # the function that reads the clock; "*": anywhere in the file(s)
    reason: str


ALLOWED = (
    Allowed("app/core/db.py", "utcnow", "the reader of the system clock for stored moments"),
    Allowed("app/core/clock.py", "_utcnow", "the reader of the system clock for the club's time"),
    Allowed(
        "app/core/backup/service.py",
        "_utcnow",
        "UTC stamps of backup files and of their status; backups do not import the database layer",
    ),
    # T2.2 / follow-up: the module is being rewritten (freeze periods) and moves to the
    # club's clock there; delete this entry with the last call.
    Allowed("app/modules/membership/", "*", "T2.2 / follow-up"),
)

TESTS_ALLOWED = (
    Allowed(
        "tests/conftest.py",
        "_session_moment",
        "the moment the run begins: the club's clock of the tests is held at it",
    ),
    Allowed(
        "tests/e2e/conftest.py",
        "server_day",
        "the live server of the browser tests is another process, on the real clock",
    ),
    # T2.2 / follow-up: these files belong to the rewrite of the membership module; they
    # move to ``club_day()`` with it.
    Allowed("tests/api/test_membership*.py", "*", "T2.2 / follow-up"),
)

# Who may read SCM_TIMEZONE (``settings.timezone``): the zone of the installation, for
# the schedule of the jobs and of the daily backup, and the default of a club's zone.
INSTALLATION_ZONE_READERS = frozenset(
    {"app/core/timezones.py", "app/core/jobs.py", "app/core/backup/scheduler.py"}
)

_CLASS_CALLS = {"date": {"today"}, "datetime": {"now", "today", "utcnow"}}
_TIME_CALLS = {"localtime", "ctime", "asctime"}
_TEMPLATE_RE = re.compile(r"\b(?:date\.today|datetime\.(?:now|today|utcnow))\s*\(")


@dataclass(frozen=True)
class Hit:
    path: str
    function: str
    line: int
    what: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line} ({self.function}): {self.what}"


def _aliases(tree: ast.AST) -> tuple[dict[str, str], set[str], set[str]]:
    """Names the file gives to ``date`` / ``datetime`` (the classes), to the ``datetime``
    module and to the ``time`` module."""
    classes: dict[str, str] = {}
    datetime_modules: set[str] = set()
    time_modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "datetime":
            for a in node.names:
                if a.name in _CLASS_CALLS:
                    classes[a.asname or a.name] = a.name
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name == "datetime":
                    datetime_modules.add(a.asname or a.name)
                elif a.name == "time":
                    time_modules.add(a.asname or a.name)
    return classes, datetime_modules, time_modules


def _clock_reads(source: str) -> list[tuple[int, str, str]]:
    """(line, enclosing function, what) for every place that reads the system clock.
    A reference counts like a call: ``default_factory=date.today`` reads it as well."""
    tree = ast.parse(source)
    classes, datetime_modules, time_modules = _aliases(tree)
    found: list[tuple[int, str, str]] = []

    def visit(node: ast.AST, function: str) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            function = node.name
        if isinstance(node, ast.Attribute):
            base = node.value
            cls = None
            if isinstance(base, ast.Name):
                cls = classes.get(base.id)
                if base.id in time_modules and node.attr in _TIME_CALLS:
                    found.append((node.lineno, function, f"time.{node.attr}"))
            elif (
                isinstance(base, ast.Attribute)
                and isinstance(base.value, ast.Name)
                and base.value.id in datetime_modules
                and base.attr in _CLASS_CALLS
            ):
                cls = base.attr
            if cls is not None and node.attr in _CLASS_CALLS[cls]:
                found.append((node.lineno, function, f"{cls}.{node.attr}"))
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(tree, "<module>")
    return found


def _hits() -> list[Hit]:
    hits: list[Hit] = []
    for path in sorted(APP.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        for line, function, what in _clock_reads(path.read_text(encoding="utf-8")):
            hits.append(Hit(rel, function, line, what))
    for pattern in ("*.html", "*.txt"):
        for path in sorted(APP.rglob(pattern)):
            rel = path.relative_to(ROOT).as_posix()
            for n, text in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if _TEMPLATE_RE.search(text):
                    hits.append(Hit(rel, "<template>", n, "a clock call in a template"))
    return hits


def _test_hits() -> list[Hit]:
    hits: list[Hit] = []
    for path in sorted(TESTS.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        for line, function, what in _clock_reads(path.read_text(encoding="utf-8")):
            hits.append(Hit(rel, function, line, what))
    return hits


def _covers(entry: Allowed, hit: Hit) -> bool:
    if entry.path.endswith("/"):
        return hit.path.startswith(entry.path)
    if not fnmatchcase(hit.path, entry.path):
        return False
    return entry.function in ("*", hit.function)


def test_the_finder_sees_every_way_to_read_the_system_clock() -> None:
    source = (
        "import datetime as dt\n"
        "import time\n"
        "from dataclasses import field\n"
        "from datetime import date, datetime as moment\n"
        "def a(today=None):\n"
        "    return today or date.today()\n"
        "def b():\n"
        "    return moment.now(), moment.today(), dt.datetime.utcnow(), dt.date.today()\n"
        "class C:\n"
        "    day: date = field(default_factory=date.today)\n"
        "def d():\n"
        "    return time.localtime()\n"
        "def fine(ctx, d):\n"
        "    '''date.today() in a docstring is not a call.'''\n"
        "    return ctx.today(), d.today, time.monotonic()\n"
    )
    assert _clock_reads(source) == [
        (6, "a", "date.today"),
        (8, "b", "datetime.now"),
        (8, "b", "datetime.today"),
        (8, "b", "datetime.utcnow"),
        (8, "b", "date.today"),
        (10, "<module>", "date.today"),
        (12, "d", "time.localtime"),
    ]


def test_nothing_under_app_reads_the_servers_clock() -> None:
    offenders = [h for h in _hits() if not any(_covers(e, h) for e in ALLOWED)]
    assert not offenders, (
        "The server's clock is read instead of the club's (see app/core/clock.py: "
        "ctx.today(), page.today(), club_today(session, club_id); a stored moment is "
        "app.core.db.utcnow()):\n" + "\n".join(str(h) for h in offenders)
    )


def test_every_allowed_place_still_reads_the_clock() -> None:
    hits = _hits()
    stale = [e for e in ALLOWED if not any(_covers(e, h) for h in hits)]
    assert not stale, f"Allow-list entries that match nothing, delete them: {stale}"
    assert all(e.reason.strip() for e in ALLOWED)


def test_the_allow_lists_cover_only_what_they_name() -> None:
    conftest = Allowed("tests/conftest.py", "_session_moment", "the held clock")
    assert _covers(conftest, Hit("tests/conftest.py", "_session_moment", 1, "datetime.now"))
    assert not _covers(conftest, Hit("tests/conftest.py", "club_day", 1, "date.today"))
    assert not _covers(conftest, Hit("tests/api/conftest.py", "_session_moment", 1, "date.today"))
    files = Allowed("tests/api/test_membership*.py", "*", "T2.2 / follow-up")
    assert _covers(files, Hit("tests/api/test_membership_summary.py", "<module>", 1, "date.today"))
    assert not _covers(files, Hit("tests/api/test_medical.py", "<module>", 1, "date.today"))
    assert not _covers(files, Hit("tests/unit/test_membership_x.py", "f", 1, "date.today"))
    folder = Allowed("app/modules/membership/", "*", "T2.2 / follow-up")
    assert _covers(folder, Hit("app/modules/membership/router.py", "page", 1, "date.today"))
    assert not _covers(folder, Hit("app/modules/membership_x/router.py", "f", 1, "date.today"))


def test_no_test_reads_the_machines_clock() -> None:
    """``TODAY = date.today()`` at the top of a test file is the machine's day at the
    moment the file was loaded; the application answers with the club's day at the
    moment it is asked. The two differ after midnight, and before it on a machine in
    another zone."""
    offenders = [h for h in _test_hits() if not any(_covers(e, h) for e in TESTS_ALLOWED)]
    assert not offenders, (
        "A test reads the machine's clock. Build dates from tests.conftest.club_day() "
        "(the club's day, held for the whole run), take a stored moment from "
        "app.core.db.utcnow(), or set the moment through clock._utcnow:\n"
        + "\n".join(str(h) for h in offenders)
    )


def test_every_allowed_test_file_still_reads_the_clock() -> None:
    hits = _test_hits()
    stale = [e for e in TESTS_ALLOWED if not any(_covers(e, h) for h in hits)]
    assert not stale, f"Allow-list entries that match nothing, delete them: {stale}"
    assert all(e.reason.strip() for e in TESTS_ALLOWED)


def test_only_the_installation_reads_scm_timezone() -> None:
    """Times are shown, and days counted, by the club's zone (``core.timezone``). The
    installation's zone is read where it belongs to the installation only."""
    offenders = []
    for path in sorted(APP.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel in INSTALLATION_ZONE_READERS:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Attribute) and node.attr == "timezone"):
                continue
            base = node.value
            settings = (
                (isinstance(base, ast.Name) and base.id == "settings")
                or (isinstance(base, ast.Attribute) and base.attr == "settings")
                or (
                    isinstance(base, ast.Call)
                    and isinstance(base.func, ast.Name)
                    and base.func.id in {"get_settings", "Settings"}
                )
            )
            if settings:
                offenders.append(f"{rel}:{node.lineno}")
    assert not offenders, (
        "SCM_TIMEZONE is read outside the installation's own places; use the club's "
        f"zone (app.core.clock.club_timezone, Page.zone): {offenders}"
    )
