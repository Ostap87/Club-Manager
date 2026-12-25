"""Where rows with an empty value stand in a list. SQLite puts NULL before everything,
PostgreSQL after everything, so an ``order_by`` over a column that may be empty says it
itself: ``.nulls_first()`` going up and ``.nulls_last()`` going down give the order the
pages have always had on SQLite."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2] / "app"
ORDERS = {"desc", "asc"}


def _sources() -> Iterator[tuple[str, ast.Module]]:
    for path in sorted(APP.rglob("*.py")):
        if "migrations" not in path.parts:
            yield (
                path.relative_to(APP.parent).as_posix(),
                ast.parse(path.read_text(encoding="utf-8")),
            )


def may_be_empty(tree: ast.Module) -> set[tuple[str, str]]:
    """(class, column) of every ``Mapped[... | None]``."""
    return {
        (cls.name, line.target.id)
        for cls in ast.walk(tree)
        if isinstance(cls, ast.ClassDef)
        for line in cls.body
        if isinstance(line, ast.AnnAssign)
        and isinstance(line.target, ast.Name)
        and ast.unparse(line.annotation).startswith("Mapped[")
        and "None" in ast.unparse(line.annotation)
    }


def _ordered(call: ast.Call) -> ast.expr | None:
    """``X.y`` of ``X.y.desc()``."""
    if isinstance(call.func, ast.Attribute) and call.func.attr in ORDERS and not call.args:
        return call.func.value
    return None


def unclear(tree: ast.Module, empty: set[tuple[str, str]]) -> list[tuple[int, str]]:
    """The places that leave it to the database. An alias (``day = Row.day``) in the same
    file is followed."""
    alias = {
        name.id: value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        for target in node.targets
        for name, value in (
            zip(target.elts, node.value.elts, strict=False)
            if isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple)
            else [(target, node.value)]
        )
        if isinstance(name, ast.Name) and isinstance(value, ast.Attribute)
    }

    def column(expr: ast.expr) -> str | None:
        if isinstance(expr, ast.Name):
            expr = alias.get(expr.id, expr)
        if (
            isinstance(expr, ast.Attribute)
            and isinstance(expr.value, ast.Name)
            and (expr.value.id, expr.attr) in empty
        ):
            return ast.unparse(expr)
        return None

    said = {
        id(node.func.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"nulls_first", "nulls_last"}
    }
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or id(node) in said:
            continue
        if (expr := _ordered(node)) is not None:
            found.append((node.lineno, column(expr)))
        elif isinstance(node.func, ast.Attribute) and node.func.attr == "order_by":
            found += [(arg.lineno, column(arg)) for arg in node.args]
    return [(line, name) for line, name in found if name is not None]


@pytest.mark.parametrize(
    ("snippet", "names"),
    [
        ("q.order_by(Row.day)", ["Row.day"]),
        ("q.order_by(Row.id, Row.day.desc())", ["Row.day"]),
        ("ways = {'-day': (Row.day.desc(),)}", ["Row.day"]),
        ("a, b = Row.id, Row.day\nq.order_by(a, b.desc())", ["Row.day"]),
        ("q.order_by(Row.day.nulls_first(), Row.day.desc().nulls_last(), Row.id)", []),
        ("a, b = Row.id, Row.day\nq.where(b > 1).order_by(b.desc().nulls_last())", []),
    ],
)
def test_the_rule_catches(snippet: str, names: list[str]) -> None:
    assert [name for _line, name in unclear(ast.parse(snippet), {("Row", "day")})] == names


def test_lists_say_where_empty_values_stand() -> None:
    sources = list(_sources())
    empty = set().union(*(may_be_empty(tree) for _where, tree in sources))
    assert ("Title", "awarded_on") in empty
    offenders = [
        f"{where}:{line}: {name}" for where, tree in sources for line, name in unclear(tree, empty)
    ]
    assert not offenders, "say .nulls_first() or .nulls_last()\n" + "\n".join(offenders)
