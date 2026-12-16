"""The rule of the club's clock (``app/core/clock.py``), held by the source itself.

Which day it is, and what time, is the club's and never the server's. So nothing under
``app/`` reads a clock on its own. Found here and refused unless the place is on
``ALLOWED`` with a reason:

* ``date.today()``, ``datetime.now()``, ``datetime.today()``, ``datetime.utcnow()``;
* ``date.fromtimestamp(...)`` and ``datetime.fromtimestamp(...)`` without a zone;
* ``time.localtime()``, ``time.gmtime()``, ``time.strftime()``, ``time.ctime()``,
  ``time.asctime()``, also imported by name;
* the day or the time of day of a UTC reading: ``utcnow().date()``, ``.weekday()``,
  ``.hour``..., also through a name (``now = utcnow()`` ... ``now.date()``);
* the clock of the database: ``func.current_date()``, ``func.now()`` and their kin,
  ``CURRENT_DATE`` / ``date('now')`` in SQL text.

A moment that is stored or compared comes from ``app.core.db.utcnow()``; "today" and the
wall clock come from the club (``ctx.today()``, ``page.today()``,
``club_today(session, club_id)``). The finder reads the syntax tree of one file: it does
not follow a moment through a call or an attribute, so it is a net for the usual ways,
not a proof.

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
    Allowed(
        "app/modules/membership/migrations/membership_0003_freeze.py",
        "flags_to_periods",
        "a migration is a script of its own: the UTC stamp of the rows it writes",
    ),
    Allowed(
        "app/modules/membership/migrations/membership_0003_freeze.py",
        "upgrade",
        "the moment of the upgrade, turned into each club's own day by club_days()",
    ),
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
)

# Who may read SCM_TIMEZONE (``settings.timezone``): the zone of the installation, for
# the schedule of the jobs and of the daily backup, and the default of a club's zone.
INSTALLATION_ZONE_READERS = frozenset(
    {"app/core/timezones.py", "app/core/jobs.py", "app/core/backup/scheduler.py"}
)

_CLASS_CALLS = {"date": {"today"}, "datetime": {"now", "today", "utcnow"}}
# Without a zone these answer in the zone of the machine (``utcfromtimestamp``: in UTC,
# as a naive value): the day of a Unix time is a day of the server.
_FROM_TIMESTAMP = {"fromtimestamp", "utcfromtimestamp"}
_TIME_CALLS = {"localtime", "gmtime", "strftime", "ctime", "asctime"}
# The readers of UTC give a moment. Its day or its time of day answers "which day is it"
# by UTC, not by the club: ``utcnow().date()`` is ``date.today()`` of a server in UTC.
_UTC_READERS = {"utcnow", "_utcnow"}
_DAY_PARTS = {
    "date",
    "time",
    "timetz",
    "weekday",
    "isoweekday",
    "isocalendar",
    "toordinal",
    "strftime",
    "year",
    "month",
    "day",
    "hour",
    "minute",
}
# The clock of the database server: ``func.current_date()`` and its kin, and the same in
# SQL text.
_SQL_CLOCK = {
    "current_date",
    "current_time",
    "current_timestamp",
    "now",
    "localtime",
    "localtimestamp",
    "sysdate",
}
_SQL_TEXT_RE = re.compile(
    r"\bCURRENT_(?:DATE|TIME|TIMESTAMP)\b"
    r"|\b(?:date|time|datetime|julianday|strftime|unixepoch)\s*\([^)]*'now'"
    r"|\bNOW\s*\(\s*\)",
    re.IGNORECASE,
)
_TEMPLATE_RE = re.compile(
    r"\b(?:date\.today|datetime\.(?:now|today|utcnow)|utcnow|time\.(?:localtime|strftime))\s*\("
)


@dataclass(frozen=True)
class Hit:
    path: str
    function: str
    line: int
    what: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line} ({self.function}): {self.what}"


@dataclass
class _Names:
    """What the file calls the things that read a clock."""

    classes: dict[str, str]  # a name of the class ``date`` / ``datetime`` -> which one
    datetime_modules: set[str]
    time_modules: set[str]
    time_functions: dict[str, str]  # ``from time import localtime as lt``: lt -> localtime

    def class_of(self, node: ast.AST) -> str | None:
        """``date`` or ``datetime`` when the expression is that class."""
        if isinstance(node, ast.Name):
            return self.classes.get(node.id)
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in self.datetime_modules
            and node.attr in _CLASS_CALLS
        ):
            return node.attr
        return None


def _names(tree: ast.AST) -> _Names:
    names = _Names({}, set(), set(), {})
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "datetime":
            for a in node.names:
                if a.name in _CLASS_CALLS:
                    names.classes[a.asname or a.name] = a.name
        elif isinstance(node, ast.ImportFrom) and node.module == "time":
            for a in node.names:
                if a.name in _TIME_CALLS:
                    names.time_functions[a.asname or a.name] = a.name
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name == "datetime":
                    names.datetime_modules.add(a.asname or a.name)
                elif a.name == "time":
                    names.time_modules.add(a.asname or a.name)
    return names


def _reads_utc(node: ast.AST) -> bool:
    """``utcnow()`` / ``_utcnow()`` / ``x.utcnow()``, also as ``now or utcnow()``."""
    if isinstance(node, ast.BoolOp):
        return any(_reads_utc(v) for v in node.values)
    if not isinstance(node, ast.Call):
        return False
    f = node.func
    return (isinstance(f, ast.Name) and f.id in _UTC_READERS) or (
        isinstance(f, ast.Attribute) and f.attr in _UTC_READERS
    )


def _utc_names(scope: ast.AST) -> set[str]:
    """Names of the scope that hold what a reader of UTC returned (``now = utcnow()``)."""
    found: set[str] = set()
    for node in ast.walk(scope):
        targets: list[ast.expr] = []
        value: ast.expr | None = None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign | ast.NamedExpr):
            targets, value = [node.target], node.value
        if value is not None and _reads_utc(value):
            found.update(t.id for t in targets if isinstance(t, ast.Name))
    return found


def _clock_reads(source: str, *, sql_text: bool = True) -> list[tuple[int, str, str]]:
    """(line, enclosing function, what) for every place that reads a clock other than
    the club's. A reference counts like a call: ``default_factory=date.today`` reads it
    as well. ``sql_text``: also look into string constants for the clock of the database
    (not in the tests, where this very file spells those words)."""
    tree = ast.parse(source)
    names = _names(tree)
    found: list[tuple[int, str, str]] = []

    def visit(node: ast.AST, function: str, utc: set[str]) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            function, utc = node.name, _utc_names(node)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            cls = names.class_of(node.func.value)
            zoned = len(node.args) > 1 or any(k.arg == "tz" for k in node.keywords)
            if cls and node.func.attr in _FROM_TIMESTAMP and not (cls == "datetime" and zoned):
                found.append((node.lineno, function, f"{cls}.{node.func.attr} without a zone"))
        if isinstance(node, ast.Attribute):
            base = node.value
            cls = names.class_of(base)
            if cls is not None and node.attr in _CLASS_CALLS[cls]:
                found.append((node.lineno, function, f"{cls}.{node.attr}"))
            in_time = isinstance(base, ast.Name) and base.id in names.time_modules
            if in_time and node.attr in _TIME_CALLS:
                found.append((node.lineno, function, f"time.{node.attr}"))
            if node.attr in _DAY_PARTS and (
                _reads_utc(base) or (isinstance(base, ast.Name) and base.id in utc)
            ):
                found.append((node.lineno, function, f"utcnow().{node.attr}"))
            is_func = (isinstance(base, ast.Name) and base.id == "func") or (
                isinstance(base, ast.Attribute) and base.attr == "func"
            )
            if is_func and node.attr in _SQL_CLOCK:
                found.append((node.lineno, function, f"func.{node.attr}"))
        if (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Load)
            and node.id in names.time_functions
        ):
            found.append((node.lineno, function, f"time.{names.time_functions[node.id]}"))
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            return  # a docstring: words about a clock, not a clock
        if (
            sql_text
            and isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and _SQL_TEXT_RE.search(node.value)
        ):
            found.append((node.lineno, function, "the clock of the database in SQL text"))
        for child in ast.iter_child_nodes(node):
            visit(child, function, utc)

    visit(tree, "<module>", _utc_names(tree))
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
        source = path.read_text(encoding="utf-8")
        for line, function, what in _clock_reads(source, sql_text=False):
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
        "from time import gmtime as g, strftime\n"
        "from sqlalchemy import func, text\n"
        "import sqlalchemy as sa\n"
        "def e(now=None):\n"
        "    now = now or utcnow()\n"
        "    return utcnow().date(), now.weekday(), db.utcnow().hour\n"
        "def f(ts):\n"
        "    a, b = date.fromtimestamp(ts), moment.fromtimestamp(time.time())\n"
        "    return a, b, time.gmtime(), time.strftime('%d')\n"
        "def h():\n"
        "    return g(), strftime('%H')\n"
        "def i(Model):\n"
        "    today = Model.day == func.current_date(), sa.func.now()\n"
        "    return today, text(\"SELECT date('now')\"), 'x >= CURRENT_DATE'\n"
        "def fine_too(ts, zone, now):\n"
        "    '''CURRENT_DATE and date('now') in a docstring are words.'''\n"
        "    stamp = utcnow()\n"
        "    local = utcnow().astimezone(zone)\n"
        "    zoned = moment.fromtimestamp(ts, zone), moment.fromtimestamp(ts, tz=zone)\n"
        "    return zoned, stamp.isoformat(), local.date(), now.date(), time.time(), func.count()\n"
    )
    assert _clock_reads(source) == [
        (6, "a", "date.today"),
        (8, "b", "datetime.now"),
        (8, "b", "datetime.today"),
        (8, "b", "datetime.utcnow"),
        (8, "b", "date.today"),
        (10, "<module>", "date.today"),
        (12, "d", "time.localtime"),
        (21, "e", "utcnow().date"),
        (21, "e", "utcnow().weekday"),
        (21, "e", "utcnow().hour"),
        (23, "f", "date.fromtimestamp without a zone"),
        (23, "f", "datetime.fromtimestamp without a zone"),
        (24, "f", "time.gmtime"),
        (24, "f", "time.strftime"),
        (26, "h", "time.gmtime"),
        (26, "h", "time.strftime"),
        (28, "i", "func.current_date"),
        (28, "i", "func.now"),
        (29, "i", "the clock of the database in SQL text"),
        (29, "i", "the clock of the database in SQL text"),
    ]
    # The tests are read without the SQL text: this file spells those words itself.
    assert len(_clock_reads(source, sql_text=False)) == 18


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
    files = Allowed("tests/api/test_some*.py", "*", "a family of files")
    assert _covers(files, Hit("tests/api/test_something.py", "<module>", 1, "date.today"))
    assert not _covers(files, Hit("tests/api/test_medical.py", "<module>", 1, "date.today"))
    assert not _covers(files, Hit("tests/unit/test_something.py", "f", 1, "date.today"))
    folder = Allowed("app/modules/sample/", "*", "a whole directory")
    assert _covers(folder, Hit("app/modules/sample/router.py", "page", 1, "date.today"))
    assert not _covers(folder, Hit("app/modules/sample_x/router.py", "f", 1, "date.today"))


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
