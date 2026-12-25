"""Architecture guards: core never depends on feature modules; savepoints are opened,
and things are done after a commit or a rollback, only through the helpers of
``app.core.db``."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[2] / "app" / "core"
APP = CORE.parent


def test_core_never_imports_modules() -> None:
    offenders = []
    for f in CORE.rglob("*.py"):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            offenders += [f"{f.name}: {n}" for n in names if n.startswith("app.modules")]
    assert not offenders, offenders


# ---- transactions: one way to open a savepoint, one way to act after a commit --------------

DB = CORE / "db.py"  # the one file that may do both by hand
SESSION_EVENTS = {"after_commit", "after_rollback", "after_soft_rollback"}
SAVEPOINT_SQL = re.compile(r"\bsavepoint\b", re.IGNORECASE)


def _docstrings(tree: ast.AST) -> set[int]:
    """Prose about savepoints is welcome; statements are what the rules look for."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                found.add(id(first.value))
    return found


def _nested_begin(call: ast.Call) -> bool:
    """``x.begin(nested=...)`` or ``x.begin(True)``: the savepoint under its other
    name. A positional argument is ``nested``; only a literal ``False`` is let through."""
    if not (isinstance(call.func, ast.Attribute) and call.func.attr == "begin"):
        return False
    if any(k.arg == "nested" for k in call.keywords):
        return True
    return any(not (isinstance(a, ast.Constant) and a.value is False) for a in call.args)


def transaction_offences(source: str) -> list[tuple[int, str]]:
    """Where a piece of code opens a savepoint by itself, or listens to the session's
    own commit and rollback events: ``(line, what to use instead)``.

    What it does not see: a name put together at run time (``getattr(session, "begin_"
    + "nested")``; the name of an event kept in a variable or built from parts and then
    handed to ``event.listen``). The rules read the source, they do not run it."""
    tree = ast.parse(source)
    prose = _docstrings(tree)
    savepoint, hooks = "app.core.db.savepoint(session)", "app.core.db.after_commit / after_rollback"
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "begin_nested":
            found.append((node.lineno, savepoint))  # called, aliased or passed on
        elif isinstance(node, ast.Call) and _nested_begin(node):
            found.append((node.lineno, savepoint))  # session.begin(nested=True), begin(True)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value == "begin_nested":  # getattr(session, "begin_nested")
                found.append((node.lineno, savepoint))
            elif id(node) not in prose and SAVEPOINT_SQL.search(node.value):
                found.append((node.lineno, savepoint))  # the statement, written out
            elif node.value in SESSION_EVENTS:  # event.listen(session, "after_commit", ...)
                found.append((node.lineno, hooks))
    return sorted(found)


@pytest.mark.parametrize(
    "snippet",
    [
        "with session.begin_nested():\n    pass",
        "nested = session.begin_nested()",
        "open_savepoint = session.begin_nested\nopen_savepoint()",
        "run(db.begin_nested)",
        'getattr(session, "begin_nested")()',
        "with session.begin(nested=True):\n    pass",
        "self.session.begin(nested=flag)",
        "with session.begin(True):\n    pass",
        "session.begin(flag)",
        'session.execute(text("SAVEPOINT row"))',
        'connection.exec_driver_sql("release savepoint row")',
        'sql = f"ROLLBACK TO SAVEPOINT {name}"',
        'event.listen(session, "after_commit", tell)',
        '@event.listens_for(Session, "after_rollback")\ndef undo(session):\n    pass',
        'event.listen(session, "after_soft_rollback", undo, once=True)',
    ],
)
def test_the_transaction_rules_catch(snippet: str) -> None:
    assert transaction_offences(snippet), snippet


@pytest.mark.parametrize(
    "snippet",
    [
        "with savepoint(session) as nested:\n    nested.rollback()",
        "with session.begin():\n    pass",
        "with session.begin(False):\n    pass",
        "with engine.begin() as connection:\n    pass",
        "after_commit(session, tell)\nafter_rollback(session, undo)",
        'def f():\n    """Runs in a savepoint; SAVEPOINT is what the database calls it."""',
        '"""A module that explains ``begin_nested`` and savepoints."""',
        'event.listen(Session, "before_flush", audit)',
        'event.listen(Session, "after_transaction_end", forget)',
        "nested = True\nbegin(nested)",
        "delete_after_commit(session, storage, keys)",
    ],
)
def test_the_transaction_rules_let_through(snippet: str) -> None:
    assert transaction_offences(snippet) == [], snippet


def test_savepoints_and_commit_hooks_go_through_the_helpers() -> None:
    """Outside ``app/core/db.py`` nothing opens a savepoint by hand or listens to the
    session's commit and rollback events.

    On SQLite a savepoint that is the first write of its transaction is committed for
    good when it is released, behind the back of the caller's commit or rollback;
    ``savepoint`` begins the transaction first. And SQLAlchemy fires ``after_commit``
    when a savepoint is released too, while nothing is stored yet; ``after_commit`` and
    ``after_rollback`` of ``app.core.db`` wait for the real end (see
    ``tests/unit/test_savepoint.py``)."""
    offenders = []
    for f in sorted(APP.rglob("*.py")):
        if f == DB:
            continue
        where = f.relative_to(APP.parent).as_posix()
        offenders += [
            f"{where}:{line}: use {instead}"
            for line, instead in transaction_offences(f.read_text(encoding="utf-8"))
        ]
    assert not offenders, "\n".join(offenders)
    # The helper file itself: one savepoint, the one listener of each event.
    by_hand = [instead for _line, instead in transaction_offences(DB.read_text(encoding="utf-8"))]
    assert len(by_hand) == 2 and len(set(by_hand)) == 2, by_hand


# ---- one router: a refused endpoint lets the write lock go -------------------------------


def test_every_router_is_the_one_of_the_program() -> None:
    """``app.core.web.release``: with FastAPI's own a refusal may keep the write lock, and
    the whole program waits."""
    offenders = []
    for f in APP.rglob("*.py"):
        if f == CORE / "web" / "release.py":
            continue
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("fastapi"):
                offenders += [f"{f.name}: {a.name}" for a in node.names if a.name == "APIRouter"]
            if isinstance(node, ast.Attribute) and node.attr == "APIRouter":
                offenders.append(f"{f.name}: .APIRouter")
    assert not offenders, offenders
