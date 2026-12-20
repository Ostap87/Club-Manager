"""Every word of the change log is a label (settings specification 4.5, acceptance 71):
each recorded column of every audited model has a label, each recorded action a key
``audit.action.<action>`` and a group of the «Вид дії» filter, each audited table an
``entity.<table>`` label."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI

from app.core.audit import kinds
from app.core.audit.labels import audited_models, entities, field_key, recorded_columns
from app.core.i18n import Translator, get_translator

ROOT = Path(__file__).resolve().parents[2] / "app"
# The actions of the hook itself (``app/core/audit/service.py``).
HOOK_ACTIONS = ("create", "update", "delete", "restore", "purge")


@pytest.fixture
def t(app: FastAPI) -> Translator:
    """The Ukrainian catalog with every module's words (the app loads the modules)."""
    return get_translator("uk")


def _recorded_actions() -> Iterator[tuple[str, str]]:
    """The literal actions of ``record(session, "<action>", ...)`` across the app."""
    for path in ROOT.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name != "record":
                continue
            if len(node.args) < 3:
                continue
            action = node.args[1]
            if isinstance(action, ast.Constant) and isinstance(action.value, str):
                yield action.value, f"{path.relative_to(ROOT)}:{node.lineno}"


def test_every_recorded_column_has_a_label(t: Translator) -> None:
    missing = [
        f"{m.local_table.name}.{column}"  # type: ignore[attr-defined]
        for m in audited_models()
        for column in recorded_columns(m)
        if field_key(m.local_table.name, column, t.has) is None  # type: ignore[attr-defined]
    ]
    assert missing == []


def test_every_audited_table_is_named(t: Translator) -> None:
    known = entities()
    missing = [
        m.local_table.name  # type: ignore[attr-defined]
        for m in audited_models()
        if m.local_table.name not in known  # type: ignore[attr-defined]
        or not t.has(known[m.local_table.name].label_key)  # type: ignore[attr-defined]
    ]
    assert missing == []
    assert [e.table for e in known.values() if not t.has(e.label_key)] == []


def test_every_recorded_action_has_a_label_and_a_group(t: Translator) -> None:
    actions = dict(_recorded_actions())
    assert len(actions) > 20  # the scan finds the calls
    for action in HOOK_ACTIONS:
        actions.setdefault(action, "app/core/audit/service.py")
    unlabelled = sorted(
        f"{a} ({at})" for a, at in actions.items() if not t.has(f"audit.action.{a}")
    )
    ungrouped = sorted(f"{a} ({at})" for a, at in actions.items() if kinds.group_of(a) is None)
    assert unlabelled == []
    assert ungrouped == []


def test_every_entry_type_of_a_recorded_action_is_named(t: Translator) -> None:
    """``record(session, action, "<entity_type>")``: what the entry is about has a label."""
    known = entities()
    missing: set[str] = set()
    for path in ROOT.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and len(node.args) >= 3):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            entity = node.args[2]
            if name != "record" or not isinstance(entity, ast.Constant):
                continue
            if not isinstance(entity.value, str):
                continue
            found = known.get(entity.value)
            key = found.label_key if found else f"entity.{entity.value}"
            if not t.has(key):
                missing.add(f"{entity.value} ({path.relative_to(ROOT)}:{node.lineno})")
    assert sorted(missing) == []
