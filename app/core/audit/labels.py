"""How the change log names what an entry is about (settings specification 4.5).

A module contributes ``AuditEntity`` objects under the extension point
``AUDIT_ENTITY_EXTENSION_POINT`` (its ``audit.py``); core never imports a module. Core's
own tables are described in ``app/core/audit/core_entities.py``. The words of a field
come from the entity (``fields``), else from the table's own key
(``<table>.field.<column>``), else from the module's form key
(``<module>.field.<column>``), else from the common labels (``field.common.<column>``);
a unit test keeps every recorded column of every audited model labelled.

``app/core/audit/describe.py`` turns an entry into what the page, the API and the export
show with these.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Mapper, Session

from app.core.db import Base
from app.core.i18n import Translator

AUDIT_ENTITY_EXTENSION_POINT = "audit.entity"
COMMON_PREFIX = "field.common."
# Never a row of a change: which record and whose club (the entry says it already) and
# the deletion mark, which is the action itself («Видалення», «Відновлення»).
HIDDEN_COLUMNS = frozenset({"id", "club_id", "deleted_at"})
# The columns a record is named by when its entity gives no ``title``.
_NAMING = ("display_name", "name", "title", "username")

# A stored value as words: an enum's label, a number with its unit. ``None``: the value
# as it is.
Formatter = Callable[[Translator, Any], str | None]
Title = Callable[[Session, str], str | None]
Url = Callable[[str], str | None]


@dataclass(frozen=True)
class AuditEntity:
    """What the log knows about one audited table (or one kind of explicit entry)."""

    # ``audit_log.entity_type``: the table's name.
    table: str
    # The ``entity.<table>`` key.
    label_key: str
    # Column -> label key; the keys of the forms are reused.
    fields: Mapping[str, str] = field(default_factory=dict)
    # Column -> formatter of a stored value (an enum's label, money).
    values: Mapping[str, Formatter] = field(default_factory=dict)
    # Which record it is, also for a deleted one: ``title(session, id)``.
    title: Title | None = None
    # The address of the record while it exists: ``url(id)``.
    url: Url | None = None
    # The module the table belongs to (the section filter); empty for core's own.
    module: str = ""
    # Column -> the table of the record it names, where the column has no foreign key
    # (``coach_user_id`` -> ``user``): the value is shown as that record's title.
    refs: Mapping[str, str] = field(default_factory=dict)
    # An explicit entry with one change per record, written ``<prefix>.<id>`` (a mark of
    # the attendance sheet): prefix -> the table of that record. The change is labelled
    # with the record's title, its values are formatted by ``values[<prefix>]``.
    keyed: Mapping[str, str] = field(default_factory=dict)
    # Columns whose value is itself a list (an explicit entry's ``{"fields": ["a", "b"]}``):
    # a list of two there is that list, not a before/after pair.
    lists: frozenset[str] = frozenset()
    # Medical details: an entry with private fields reads «Змінено медичні дані (без
    # значень)» instead of naming them.
    medical: bool = False
    # An important entry is kept longer than an ordinary one (``kinds.is_important``,
    # which also names the actions that are important whatever they are about): money,
    # rights, accounts, consents, medical and insurance documents.
    important: bool = False
    # The same for an entry of an ordinary table that touches one of these columns.
    important_fields: frozenset[str] = frozenset()
    # The words of an explicit entry's ``summary`` (an import's counts): ``summary(t,
    # entry)`` -> ``describe.Summary`` or None for «Докладно».
    summary: Callable[[Translator, Any], Any] | None = None


def entities() -> dict[str, AuditEntity]:
    """Core's entities and the modules' contributions, by table."""
    from app.core.audit.core_entities import CORE_ENTITIES
    from app.core.modules.registry import registry

    found = {e.table: e for e in CORE_ENTITIES}
    for module, entity in registry.extensions(AUDIT_ENTITY_EXTENSION_POINT):
        if not isinstance(entity, AuditEntity):
            raise TypeError(f"{module}: {AUDIT_ENTITY_EXTENSION_POINT} items must be AuditEntity")
        found[entity.table] = entity if entity.module else replace(entity, module=module)
    return found


# ---- models -------------------------------------------------------------------------------


def mapper_of(table: str | None) -> Mapper[Any] | None:
    """The mapper of the model whose table is ``table`` (core never imports a module)."""
    if not table:
        return None
    for mapper in Base.registry.mappers:
        if getattr(mapper.local_table, "name", None) == table:
            return mapper
    return None


def audited_models() -> list[Mapper[Any]]:
    """Every model whose changes the hook records (``__audited__``)."""
    return sorted(
        (m for m in Base.registry.mappers if getattr(m.class_, "__audited__", False)),
        key=lambda m: str(getattr(m.local_table, "name", "")),
    )


def recorded_columns(mapper: Mapper[Any]) -> list[str]:
    """The columns an entry of ``mapper``'s table may show as a row, in model order, then
    its many-to-many lists."""
    from app.core.audit.service import IGNORED_FIELDS, linked_lists

    excluded: frozenset[str] = getattr(mapper.class_, "__audit_exclude__", frozenset())
    return [
        a.key
        for a in mapper.column_attrs
        if a.key not in excluded and a.key not in IGNORED_FIELDS and a.key not in HIDDEN_COLUMNS
    ] + linked_lists(mapper)


def module_of(table: str | None) -> str:
    """The module whose entity or model is ``table``; empty for core's own and for an
    entry that is neither."""
    if not table:
        return ""
    contributed = entities().get(table)
    if contributed is not None:
        return contributed.module
    mapper = mapper_of(table)
    if mapper is None:
        return ""
    parts = mapper.class_.__module__.split(".")
    return parts[2] if parts[:2] == ["app", "modules"] and len(parts) > 2 else ""


def field_key(table: str | None, column: str, has: Callable[[str], bool]) -> str | None:
    """The label key of ``column`` in an entry about ``table``; None when there is none
    (the page then prints the column's name, which the labels test keeps from happening)."""
    entity = entities().get(table or "")
    if entity is not None and column in entity.fields:
        return entity.fields[column]
    module = module_of(table)
    # A table's own label (``training_group_waitlist.field.position``) wins over the
    # module's and the common one.
    candidates = [f"{table}.field.{column}"] if table else []
    if module:
        candidates.append(f"{module}.field.{column}")
    candidates.append(f"{COMMON_PREFIX}{column}")
    return next((key for key in candidates if has(key)), None)


def keyed_record(table: str | None, column: str) -> tuple[str, str, str] | None:
    """``(prefix, table, id)`` of a change written per record (``AuditEntity.keyed``)."""
    entity = entities().get(table or "")
    prefix, dot, record_id = column.partition(".")
    if entity is None or not dot or prefix not in entity.keyed:
        return None
    return prefix, entity.keyed[prefix], record_id


def ref_table(table: str | None, column: str) -> str | None:
    """The table of the record ``column`` names: the entity's ``refs``, else the
    column's foreign key, else what a many-to-many list holds."""
    entity = entities().get(table or "")
    if entity is not None and column in entity.refs:
        return entity.refs[column]
    mapper = mapper_of(table)
    if mapper is not None and column in mapper.relationships:
        return str(getattr(mapper.relationships[column].mapper.local_table, "name", "")) or None
    col = mapper.columns.get(column) if mapper is not None else None
    if col is None:
        return None
    for fk in col.foreign_keys:
        return str(fk.column.table.name)
    return None


# ---- records ------------------------------------------------------------------------------


def _get(session: Session, mapper: Mapper[Any], entity_id: str) -> Any:
    keys = entity_id.split(":") if len(mapper.primary_key) > 1 else [entity_id]
    if len(keys) != len(mapper.primary_key):
        return None
    try:
        return session.get(mapper.class_, keys if len(keys) > 1 else keys[0])
    except Exception:  # an identifier of another shape (an old or explicit entry)
        return None


def load(session: Session, table: str | None, entity_id: str | None) -> Any:
    """The record, also a soft-deleted one; None when it is gone or not a table."""
    mapper = mapper_of(table)
    if mapper is None or not entity_id:
        return None
    return _get(session, mapper, entity_id)


def exists(session: Session, table: str | None, entity_id: str | None) -> bool:
    """Whether the record is there and not deleted."""
    obj = load(session, table, entity_id)
    return obj is not None and getattr(obj, "deleted_at", None) is None


def gone_title(session: Session, table: str, entity_id: str) -> str | None:
    """The title the entry of a removal for good kept of the record (``_title``): the
    entries of its life go after the shorter term, and name it no longer then. None for a
    record that is there, and for an entry that is not about a table."""
    from app.core.models import AuditLog

    if mapper_of(table) is None or load(session, table, entity_id) is not None:
        return None

    rows = session.scalars(
        select(AuditLog.changes)
        .where(
            AuditLog.entity_type == table,
            AuditLog.entity_id == entity_id,
            AuditLog.action == "purge",
        )
        .order_by(AuditLog.created_at.desc())
        .limit(1)
    )
    for changes in rows:
        if isinstance(changes, Mapping) and isinstance(changes.get("_title"), str):
            return str(changes["_title"]).strip() or None
    return None


def last_values(session: Session, table: str, entity_id: str) -> dict[str, Any] | None:
    """The record's last known values from its own entries, newest first (a record
    removed for good is named by what the log remembers of it)."""
    from app.core.models import AuditLog

    rows = session.scalars(
        select(AuditLog.changes)
        .where(AuditLog.entity_type == table, AuditLog.entity_id == entity_id)
        .order_by(AuditLog.created_at.desc())
        .limit(20)
    )
    values: dict[str, Any] = {}
    for changes in rows:
        if not isinstance(changes, Mapping):
            continue
        for key, value in changes.items():
            if key.startswith("_") or key in values:
                continue
            if isinstance(value, list) and len(value) == 2:
                value = value[1] if value[1] is not None else value[0]
            values[key] = value
    return values or None


def _join(*parts: Any) -> str | None:
    text = " ".join(str(p).strip() for p in parts if p not in (None, "") and str(p).strip())
    return text or None


def titled(table: str, render: Callable[[Any], Any]) -> Title:
    """``title(session, id)`` from ``render(record)``; for a record removed for good,
    ``render`` gets what the log remembers of it."""

    def title(session: Session, entity_id: str) -> str | None:
        obj = load(session, table, entity_id)
        if obj is None:
            remembered = last_values(session, table, entity_id)
            if remembered is None:
                return None
            obj = SimpleNamespace(**remembered)
        try:
            text = render(obj)
        except (AttributeError, KeyError, TypeError, ValueError):
            return None
        return str(text).strip() or None if text is not None else None

    return title


def named(table: str, *columns: str) -> Title:
    """``title`` from the record's columns joined by a space (``last_name first_name``)."""
    return titled(table, lambda r: _join(*(getattr(r, c, None) for c in columns)))


def _plain(value: Any) -> str | None:
    """A value inside a title: a date as the forms print it (``12.03.2026``)."""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    text = str(value)
    try:
        return date.fromisoformat(text[:10]).strftime("%d.%m.%Y") if len(text) >= 10 else text
    except ValueError:
        return text


def record_title(session: Session, table: str, entity_id: str) -> str | None:
    """The title of any record: its entity's ``title``, else its naming column. Of a
    record removed for good: what its removal's entry kept, else what the entries of its
    life still say."""
    kept = gone_title(session, table, entity_id)
    if kept is not None:
        return kept
    entity = entities().get(table)
    if entity is not None and entity.title is not None:
        return entity.title(session, entity_id)
    return default_title(session, table, entity_id)


def owned(table: str, column: str, parent: str, *own: str) -> Title:
    """``title`` of a record that belongs to another (an athlete's weighing): the
    owner's title and the record's own columns, «<athlete> · 12.03.2026»."""

    def title(session: Session, entity_id: str) -> str | None:
        obj: Any = load(session, table, entity_id)
        if obj is None:
            obj = SimpleNamespace(**(last_values(session, table, entity_id) or {}))
        owner_id = getattr(obj, column, None)
        parts = [record_title(session, parent, str(owner_id)) if owner_id else None]
        parts += [_plain(getattr(obj, c, None)) for c in own]
        return " · ".join(p for p in parts if p) or None

    return title


def default_title(session: Session, table: str, entity_id: str) -> str | None:
    """A record's name when its entity gives no ``title``: the first of its naming
    columns that holds something."""
    obj = load(session, table, entity_id)
    values: Mapping[str, Any] | None
    if obj is not None:
        values = {c: getattr(obj, c, None) for c in _NAMING}
    else:
        values = last_values(session, table, entity_id)
    if not values:
        return None
    return next((str(values[c]) for c in _NAMING if values.get(c)), None)


def path(template: str) -> Url:
    """``url(id)`` from an address with ``{id}``."""
    return lambda entity_id: template.format(id=entity_id)


# ---- values -------------------------------------------------------------------------------


def choice(prefix: str) -> Formatter:
    """An enum's label: the key ``<prefix><value>``."""

    def fmt(t: Translator, value: Any) -> str | None:
        key = f"{prefix}{value}"
        return t.gettext(key) if t.has(key) else None

    return fmt


def choices(mapping: Mapping[str, str]) -> Formatter:
    """An enum's label from an explicit value -> key map."""

    def fmt(t: Translator, value: Any) -> str | None:
        key = mapping.get(str(value))
        return t.gettext(key) if key and t.has(key) else None

    return fmt


def decimal(value: Any, places: int | None = None) -> str | None:
    """A number as the forms print it: a decimal comma (W-20), no trailing zeros."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if places is not None:
        text = f"{number:.{places}f}"
    else:
        text = f"{number:f}".rstrip("0").rstrip(".") if number % 1 else str(int(number))
    return text.replace(".", ",")


def number(unit_key: str | None = None, places: int | None = None) -> Formatter:
    """A number with a decimal comma and its unit (``{n}`` in ``unit_key``)."""

    def fmt(t: Translator, value: Any) -> str | None:
        text = decimal(value, places)
        if text is None:
            return None
        return t.gettext(unit_key, n=text) if unit_key and t.has(unit_key) else text

    return fmt


def money() -> Formatter:
    """An amount with two decimals and a comma (the currency is its own field)."""
    return number(places=2)


def joined(fmt: Formatter) -> Formatter:
    """Each item of a list through ``fmt``, joined by commas."""

    def each(t: Translator, value: Any) -> str | None:
        if not isinstance(value, list | tuple):
            return fmt(t, value)
        return ", ".join(fmt(t, v) or str(v) for v in value) or None

    return each
