"""Every way personal data leaves the program is counted next to its entry in the change log."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "app"

# Exports that name no people outside the staff: entries of the change log, the club's
# expenses.
NOT_PEOPLE = {"core/audit/export.py", "modules/expenses/service.py"}


def _name(node: ast.Call) -> str:
    f = node.func
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")


def test_every_recorded_export_is_counted() -> None:
    exports: set[str] = set()
    missing: list[str] = []
    for path in ROOT.rglob("*.py"):
        where = path.relative_to(ROOT).as_posix()
        for fn in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)]
            recorded = any(
                _name(c) == "record"
                and len(c.args) > 1
                and isinstance(c.args[1], ast.Constant)
                and c.args[1].value in ("export", "print")
                for c in calls
            )
            if not recorded or where in NOT_PEOPLE:
                continue
            exports.add(where)
            if not any(_name(c) == "count_export" for c in calls):
                missing.append(f"{where}:{fn.name}")
    assert len(exports) >= 11  # the scan finds them
    assert missing == []
