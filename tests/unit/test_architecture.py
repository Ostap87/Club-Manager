"""Architecture guards: core never depends on feature modules, savepoints are opened
only through the helper that is safe on SQLite."""

from __future__ import annotations

import ast
from pathlib import Path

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


def test_savepoints_are_opened_only_through_the_helper() -> None:
    """``session.begin_nested()`` is called in one place, ``app.core.db.savepoint``. On
    SQLite a savepoint that is the first write of its transaction is committed for good
    when it is released, behind the back of the caller's commit or rollback; the helper
    begins the transaction first (see ``tests/unit/test_savepoint.py``)."""
    offenders = []
    for f in sorted(APP.rglob("*.py")):
        if f == CORE / "db.py":
            continue
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            called = node.func if isinstance(node, ast.Call) else None
            if isinstance(called, ast.Attribute) and called.attr == "begin_nested":
                offenders.append(f"{f.relative_to(APP.parent).as_posix()}:{node.lineno}")
    assert not offenders, f"use app.core.db.savepoint(session) instead: {offenders}"
    helper = ast.parse((CORE / "db.py").read_text(encoding="utf-8"))
    calls = [
        n
        for n in ast.walk(helper)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "begin_nested"
    ]
    assert len(calls) == 1  # the helper itself, and nothing else in that file
