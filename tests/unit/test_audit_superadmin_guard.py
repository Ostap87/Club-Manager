"""Guard of the change log's super-administrator rule (roles.md 10.7 item 8): every reader
of ``audit_log`` outside ``app/core/audit/`` goes through
``app.core.audit.visibility.visible_to``, or is in ``ALLOWED`` with the reason it can never
show a ``user`` or ``user_club`` row.

A read is a ``select``/``query``/``get``/``select_from``/``join`` that names ``AuditLog``,
or SQL text that reads ``FROM audit_log``. It passes when the same function also calls
``visible_to``. Writers (``record`` and the audit hooks) live in ``app/core/audit/``;
``insert`` is not a read. Migrations are outside ``app/`` and are not scanned: they run
without a viewer."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "app"
AUDIT_PACKAGE = APP / "core" / "audit"
MODEL = "AuditLog"
GUARD = "visible_to"
READS = {"select", "query", "get", "select_from", "join", "outerjoin"}
RAW_READ = re.compile(r"\b(from|join)\s+audit_log\b", re.IGNORECASE)

# (file under app/, function) -> why it never shows a row about an account.
ALLOWED: dict[tuple[str, str], str] = {
    ("core/auth/devices.py", "admit"): (
        "only a count of the refusals for too many new devices of the account that signs "
        "in; nothing of an entry is shown"
    ),
    ("core/trash.py", "TrashService.hold_until"): "entity_type == 'trash' only",
    ("core/trash.py", "TrashService._last_notice"): "entity_type == 'trash' only",
    ("core/trash.py", "_audit_marks"): "entity_type == 'trash' only, only the ids",
    ("modules/athletes/profile_routes.py", "athlete_profile"): (
        "entity_type 'athlete' / 'athlete_parent' of one athlete only"
    ),
    ("modules/attendance/qr.py", "_overruled"): "entity_type 'attendance_device' only",
    ("modules/summary/delivery.py", "_claims"): "entity_type 'summary_letter', only the counts",
    ("modules/summary/sections.py", "_status_changes"): "entity_type 'athlete' only",
}


def _names(node: ast.AST) -> bool:
    return any(isinstance(n, ast.Name) and n.id == MODEL for n in ast.walk(node))


def _docstrings(tree: ast.AST) -> set[int]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                found.add(id(first.value))
    return found


def _is_read(node: ast.AST, prose: set[int]) -> bool:
    if isinstance(node, ast.Call):
        f = node.func
        name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
        return name in READS and any(_names(a) for a in [*node.args, *node.keywords])
    return (
        id(node) not in prose
        and isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and bool(RAW_READ.search(node.value))
    )


def _calls_guard(node: ast.AST) -> bool:
    for n in ast.walk(node):
        if isinstance(n, ast.Call):
            f = n.func
            if (isinstance(f, ast.Name) and f.id == GUARD) or (
                isinstance(f, ast.Attribute) and f.attr == GUARD
            ):
                return True
    return False


def unguarded_reads(source: str) -> list[str]:
    """The functions (``Class.method`` or ``<module>``) of a piece of code that read the
    change log without calling ``visible_to``."""
    tree = ast.parse(source)
    prose = _docstrings(tree)
    found: list[str] = []

    def visit(node: ast.AST, scope: list[str], owner: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                visit(child, [*scope, child.name], child)
                continue
            if _is_read(child, prose) and not _calls_guard(owner):
                name = ".".join(scope) or "<module>"
                if name not in found:
                    found.append(name)
            visit(child, scope, owner)

    visit(tree, [], tree)
    return found


def _app_files() -> list[Path]:
    return [f for f in APP.rglob("*.py") if AUDIT_PACKAGE not in f.parents]


@pytest.mark.parametrize(
    "snippet",
    [
        "def f(db):\n    return db.scalars(select(AuditLog).where(AuditLog.club_id == 1))",
        "def f(db):\n    return db.execute(select(AuditLog.id, AuditLog.changes))",
        "def f(db):\n    return db.scalar(select(func.count()).select_from(AuditLog))",
        "def f(db):\n    return db.get(AuditLog, 'x')",
        "def f(db):\n    return db.query(AuditLog).all()",
        "def f(db):\n    return db.execute(select(User).join(AuditLog, AuditLog.actor_id == 1))",
        "def f(db):\n    return db.execute(text('SELECT * FROM audit_log'))",
        "class S:\n    def f(self):\n        return select(AuditLog)",
        "rows = select(AuditLog)",
        # The guard in another function does not count.
        "def g(db, a):\n    return visible_to(db, a)\n"
        "def f(db):\n    return db.scalars(select(AuditLog))",
    ],
)
def test_the_guard_catches(snippet: str) -> None:
    assert unguarded_reads(snippet)


@pytest.mark.parametrize(
    "snippet",
    [
        "def f(db, a):\n    return db.scalars(select(AuditLog).where(visible_to(db, a)))",
        "def f(db, a):\n    c = v.visible_to(db, a)\n    return db.scalars(select(AuditLog))",
        "def f(db):\n    db.execute(insert(AuditLog.__table__).values(id='x'))",  # a writer
        "def f(db):\n    return db.scalars(select(User))",
        # Prose about the table is not SQL text.
        'def f():\n    """Rows come from audit_log."""\n    return 1',
    ],
)
def test_the_guard_lets_through(snippet: str) -> None:
    assert not unguarded_reads(snippet)


def test_every_reader_of_the_change_log_goes_through_visible_to() -> None:
    found = set()
    for f in _app_files():
        rel = f.relative_to(APP).as_posix()
        for name in unguarded_reads(f.read_text(encoding="utf-8")):
            found.add((rel, name))
    new = sorted(found - ALLOWED.keys())
    assert not new, (
        "These read audit_log without app.core.audit.visibility.visible_to; add it, or "
        f"(only if the read can never show a 'user' or 'user_club' row) list it in ALLOWED: {new}"
    )
    # No stale entries: an allowed reader that is gone, or now guarded, leaves the list.
    stale = sorted(ALLOWED.keys() - found)
    assert not stale, f"ALLOWED lists readers that no longer read unguarded: {stale}"


def test_the_guard_finds_a_new_reader_in_the_application(tmp_path: Path) -> None:
    """The failing side on real code: a copy of a guarded reader with ``visible_to`` taken
    out is reported."""
    widgets = (APP / "modules" / "dashboard" / "widgets.py").read_text(encoding="utf-8")
    assert "recent_changes" not in unguarded_reads(widgets)
    stripped = widgets.replace("visible_to(db, ctx.actor),", "")
    assert stripped != widgets
    assert "recent_changes" in unguarded_reads(stripped)
