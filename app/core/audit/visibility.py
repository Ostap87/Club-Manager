"""What of the change log nobody but the super-administrator sees (owner's decision Q8-9,
``docs/development/design/roles.md`` 10.7 item 8).

The super-administrator's role is never shown in the interface. For any other viewer
(an administrator with the audit right, a coach with the administrator's powers):

* the entries about a super-administrator's account (``user`` with their id) and their
  place in a club (``user_club`` whose id starts with ``<their id>:``) are left out;
* the field ``is_superadmin`` is taken out of the details of a ``user`` entry, and an
  entry where it was the only changed field is left out;
* the entries about the club options only that role sees and sets (``head_only``) are left
  out.

Entries are left out in SQL (``visible_to``), so the count and the paging of the log stay
right; the field is taken out of what is shown by ``without_flag``, which
``privacy.visible_changes`` calls. Writing is not changed: the flag stays in the stored
row, a change of it is a security event the super-administrator sees.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import (
    Boolean,
    ColumnElement,
    String,
    and_,
    case,
    cast,
    false,
    func,
    literal,
    or_,
    select,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import InstrumentedAttribute, Session
from sqlalchemy.sql.compiler import SQLCompiler
from sqlalchemy.sql.functions import FunctionElement
from sqlalchemy.sql.visitors import InternalTraversal

from app.core.context import Actor
from app.core.models import AuditLog, ClubOptionValue, User

FLAG = "is_superadmin"
USER = "user"
MEMBERSHIP = "user_club"
OPTION = "club_option"


def superadmin_ids(db: Session) -> list[str]:
    """Every account with the flag (there may be more than one)."""
    return list(db.scalars(select(User.id).where(User.is_superadmin.is_(True))))


def _head_only_rows(db: Session) -> list[str]:
    """The ids of the stored values of the options that are the super-administrator's
    alone; of the ones reset since, by the key their own entries name."""
    from app.core.options import declared  # it imports more than the readers of this need

    keys = {k for k, found in declared().items() if found.option.head_only}
    found = set(db.scalars(select(ClubOptionValue.id).where(ClubOptionValue.key.in_(keys))))
    told = select(AuditLog.entity_id, AuditLog.changes).where(AuditLog.entity_type == OPTION)
    for entity_id, changes in db.execute(told.where(AuditLog.action != "update")):
        key = (changes or {}).get("key")
        if entity_id and keys & set(key if isinstance(key, list) else [key]):
            found.add(entity_id)
    return sorted(found)


def visible_to(db: Session, actor: Actor) -> ColumnElement[bool]:
    """The condition on ``audit_log`` rows the viewer may see: everything for the
    super-administrator; for anybody else, not the rows about a super-administrator's
    account or membership and not a ``user`` row whose only change is the flag. Every
    query of the change log adds it."""
    if actor.is_superadmin:
        return true()
    entity_id = func.coalesce(AuditLog.entity_id, "")
    hidden: list[ColumnElement[bool]] = []
    ids = superadmin_ids(db)
    if ids:
        hidden.append((AuditLog.entity_type == USER) & entity_id.in_(ids))
        hidden.extend(
            (AuditLog.entity_type == MEMBERSHIP) & entity_id.startswith(f"{uid}:", autoescape=True)
            for uid in ids
        )
    options = _head_only_rows(db)
    if options:
        hidden.append((AuditLog.entity_type == OPTION) & entity_id.in_(options))
    # A row that changed nothing but the flag (a row without the key or without details
    # never matches).
    hidden.append((AuditLog.entity_type == USER) & only_key_changed(AuditLog.changes, FLAG))
    return ~or_(false(), *hidden)


class only_key_changed(FunctionElement[bool]):
    """True when the JSON details hold ``key`` and nothing else; false (never NULL) for
    any other details, no details or details that are not an object. Written per
    dialect: SQLite (the default) with its JSON functions, PostgreSQL with ``jsonb``."""

    name = "only_key_changed"
    type = Boolean()
    inherit_cache = True
    # The key is part of the SQL, so it is part of the statement cache's key too.
    _traverse_internals = [
        *FunctionElement._traverse_internals,
        ("key", InternalTraversal.dp_string),
    ]

    def __init__(self, column: ColumnElement[Any] | InstrumentedAttribute[Any], key: str) -> None:
        self.key = key
        super().__init__(column)

    @property
    def column(self) -> ColumnElement[Any]:
        return next(iter(self.clauses))


@compiles(only_key_changed)
def _only_key_changed_sqlite(element: only_key_changed, compiler: SQLCompiler, **kw: Any) -> str:
    path = f"$.{element.key}"
    column = element.column
    expr = func.json_type(column, path).is_not(None) & (
        func.coalesce(func.json_remove(column, path, type_=String), "") == "{}"
    )
    return f"({compiler.process(expr, **kw)})"


@compiles(only_key_changed, "postgresql")
def _only_key_changed_postgresql(
    element: only_key_changed, compiler: SQLCompiler, **kw: Any
) -> str:
    # The column is ``json``: cast to ``jsonb`` for its operators. ``CASE`` keeps ``-``
    # away from a scalar (it raises on one) and turns a NULL into false.
    doc = cast(element.column, JSONB)
    expr = case(
        (
            and_(func.jsonb_typeof(doc) == "object", doc.has_key(element.key)),
            doc.op("-", return_type=JSONB)(literal(element.key, String))
            == cast(literal("{}", String), JSONB),
        ),
        else_=false(),
    )
    return f"({compiler.process(expr, **kw)})"


def without_flag(
    entity_type: str | None, changes: Mapping[str, Any], superadmin: bool
) -> Mapping[str, Any]:
    """``changes`` of a ``user`` entry without the flag, for a viewer who is not the
    super-administrator (a new dict; the row's own is never changed)."""
    if superadmin or entity_type != USER or FLAG not in changes:
        return changes
    return {k: v for k, v in changes.items() if k != FLAG}
