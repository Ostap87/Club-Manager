"""How the change log names what an entry is about (settings specification 4.5).

A module contributes ``AuditEntity`` objects under the extension point
``AUDIT_ENTITY_EXTENSION_POINT`` (its ``audit.py``); core never imports a module. This
is the foundation's stub: the entities are collected, and ``describe`` still gives the
raw view the log page shows today (the action, the table, the record's id, the changed
columns as stored).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy.orm import Session

AUDIT_ENTITY_EXTENSION_POINT = "audit.entity"


@dataclass(frozen=True)
class AuditEntity:
    """What the log knows about one audited table."""

    # ``audit_log.entity_type``: the table's name.
    table: str
    # The existing ``entity.<table>`` key.
    label_key: str
    # Column -> label key; the keys of the forms are reused.
    fields: Mapping[str, str] = field(default_factory=dict)
    # Column -> formatter of a stored value (an enum's label, a linked record's title).
    values: Mapping[str, Callable[[Any], str]] = field(default_factory=dict)
    # Which record it is, also for a deleted one: ``title(session, id)``.
    title: Callable[[Session, str], str | None] | None = None
    # The address of the record while it exists: ``url(id)``.
    url: Callable[[str], str | None] | None = None
    # The module the table belongs to (the section filter); empty for core's own.
    module: str = ""


class AuditRow(Protocol):
    action: str
    entity_type: str | None
    entity_id: str | None
    changes: Any


@dataclass(frozen=True)
class AuditDescription:
    action: str
    entity_type: str | None
    entity_id: str | None
    changes: Mapping[str, Any]


def entities() -> dict[str, AuditEntity]:
    """The contributed entities by table (empty until the modules fill their ``audit.py``)."""
    from app.core.modules.registry import registry

    return {e.table: e for _module, e in registry.extensions(AUDIT_ENTITY_EXTENSION_POINT)}


def describe(row: AuditRow) -> AuditDescription:
    """Today's raw view of an entry: what the log page prints without any labels."""
    changes = row.changes if isinstance(row.changes, Mapping) else {}
    return AuditDescription(row.action, row.entity_type, row.entity_id, dict(changes))
