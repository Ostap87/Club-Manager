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
from app.core.audit.labels import (
    HIDDEN_COLUMNS,
    audited_models,
    entities,
    field_key,
    recorded_columns,
)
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


def _tablenames() -> dict[str, str]:
    """``Model.__tablename__`` of every model class of the app, by class name."""
    found: dict[str, str] = {}
    for path in ROOT.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.ClassDef):
                continue
            for item in node.body:
                if (
                    isinstance(item, ast.Assign)
                    and any(getattr(t, "id", "") == "__tablename__" for t in item.targets)
                    and isinstance(item.value, ast.Constant)
                ):
                    found[node.name] = str(item.value.value)
    return found


def _dict_keys(node: ast.AST, scope: ast.AST) -> Iterator[str]:
    """The literal keys of a ``changes`` value: a dict literal, or a variable that is
    built in the same function from a dict literal and ``var["key"] = ...``."""
    if isinstance(node, ast.BoolOp):  # ``changes or None``
        for value in node.values:
            yield from _dict_keys(value, scope)
        return
    if isinstance(node, ast.Dict):
        for key in node.keys:
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                yield key.value
        return
    if not isinstance(node, ast.Name):
        return
    for item in ast.walk(scope):
        if not isinstance(item, ast.Assign | ast.AnnAssign):
            continue
        targets = item.targets if isinstance(item, ast.Assign) else [item.target]
        for target in targets:
            if isinstance(target, ast.Name) and target.id == node.id and item.value is not None:
                if isinstance(item.value, ast.Dict):
                    yield from _dict_keys(item.value, scope)
            elif (
                isinstance(target, ast.Subscript)
                and isinstance(target.value, ast.Name)
                and target.value.id == node.id
            ):
                # ``var["key"]``, also ``var["a" if ... else "b"]``
                key = target.slice
                for part in (key.body, key.orelse) if isinstance(key, ast.IfExp) else (key,):
                    if isinstance(part, ast.Constant) and isinstance(part.value, str):
                        yield part.value


# Helpers that pass their keyword arguments on as ``changes`` of one entity.
_WRAPPERS = {("modules/cloud/service.py", "_audit"): "cloud"}


def _recorded_change_keys() -> Iterator[tuple[str, str, str]]:
    """``(entity_type, key, where)`` of every literal key of ``changes`` passed to
    ``record(session, action, entity_type, ..., changes=...)`` across the app."""
    tables = _tablenames()
    for path in ROOT.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        where = path.relative_to(ROOT).as_posix()
        consts = {
            target.id: node.value.value
            for node in tree.body
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
            for target in node.targets
            if isinstance(target, ast.Name) and isinstance(node.value.value, str)
        }
        functions = [
            n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
        ]
        for function in functions:
            for node in ast.walk(function):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                wrapped = _WRAPPERS.get((where, name))
                if wrapped is not None:
                    for kw in node.keywords:
                        if kw.arg is None:
                            for key in _dict_keys(kw.value, function):
                                yield wrapped, key, f"{where}:{node.lineno}"
                        elif kw.arg != "summary":
                            yield wrapped, kw.arg, f"{where}:{node.lineno}"
                    continue
                if name != "record" or len(node.args) < 3:
                    continue
                changes = next((k.value for k in node.keywords if k.arg == "changes"), None)
                if changes is None:
                    continue
                entity = node.args[2]
                if isinstance(entity, ast.Constant) and isinstance(entity.value, str):
                    table = entity.value
                elif isinstance(entity, ast.Name) and entity.id in consts:
                    table = consts[entity.id]
                elif (
                    isinstance(entity, ast.Attribute)
                    and entity.attr == "__tablename__"
                    and isinstance(entity.value, ast.Name)
                    and entity.value.id in tables
                ):
                    table = tables[entity.value.id]
                else:
                    continue  # an entry about whatever table is passed in (the hook's own)
                for key in _dict_keys(changes, function):
                    yield table, key, f"{where}:{node.lineno}"


def test_every_key_of_an_explicit_entry_has_a_label(t: Translator) -> None:
    """``record(..., changes={"logo": ...})``: the page, the summary and the export name
    every key in words, never ``logo``."""
    found = list(_recorded_change_keys())
    assert len(found) > 20  # the scan finds the calls
    missing = sorted(
        f"{table}.{key} ({at})"
        for table, key, at in found
        if not key.startswith("_")
        and key not in HIDDEN_COLUMNS
        and field_key(table, key, t.has) is None
    )
    assert missing == []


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
