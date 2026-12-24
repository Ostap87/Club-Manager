"""Private fields of the audit log: recorded as changed, never with a value.

A model lists them in ``__audit_private__`` (medical details and free text about a person,
where health details end up). The writer (``redact``) keeps only their names in
``changes["_private"]`` and, for a file field (``*_key``), what happened to the file in
``changes["_files"]``; never a value and never a storage key. Every reader goes through
``visible_changes`` / ``visible_entry``, which also masks the values an old row may still
hold, so the rule lives in one place. The core finds a model by its table name in the
mapper registry and never imports a module.

The entry of a removal for good (``purge``) holds no value of any field, private or not:
the writer (``service._removed``) stores the record's title in ``changes["_title"]`` and
the names of the fields that were filled in ``_private``. An entry an older version stored
with the whole record is masked here the same way when it is read. The exception is a right
or a setting of the club (``__audit_keep_values__`` of its model): its row is deleted when
the default comes back, and the log must say which right or setting it was.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.core.audit.visibility import without_flag
from app.core.config import get_settings
from app.core.db import Base
from app.core.i18n import get_translator

PRIVATE = "_private"
FILES = "_files"
TITLE = "_title"  # of a purge entry: which record it was, in words
PURGE = "purge"
REDACT = "redact"  # the entry of a one-time redaction (migration core_0011)
HIDDEN = "audit.private.hidden"
FILE_TEXTS = {
    "added": "audit.private.file_added",
    "replaced": "audit.private.file_replaced",
    "removed": "audit.private.file_removed",
}

Gettext = Callable[[str], str]


def default_gettext() -> Gettext:
    """The texts of the installation's language, for a reader without a page (the API)."""
    return get_translator(get_settings().default_locale).gettext


def private_fields(entity_type: str | None) -> frozenset[str]:
    """``__audit_private__`` of the model whose table is ``entity_type`` (empty for any
    other entry: a login, an export, an entity type that is not a table)."""
    if not entity_type:
        return frozenset()
    found: set[str] = set()
    for mapper in Base.registry.mappers:
        if getattr(mapper.local_table, "name", None) == entity_type:
            found.update(getattr(mapper.class_, "__audit_private__", frozenset()))
    return frozenset(found)


def keeps_values(entity_type: str | None) -> bool:
    """Whether the table is one of rights or settings (``__audit_keep_values__``), whose
    removal is recorded with its values."""
    return bool(entity_type) and any(
        getattr(mapper.local_table, "name", None) == entity_type
        and getattr(mapper.class_, "__audit_keep_values__", False)
        for mapper in Base.registry.mappers
    )


def _pair(value: Any) -> tuple[Any, Any]:
    if isinstance(value, list | tuple) and len(value) == 2:
        return value[0], value[1]
    return None, value


def file_status(before: Any, after: Any) -> str | None:
    """What happened to a stored file: added, replaced, removed (None: nothing)."""
    if before == after:
        return None
    if not before:
        return "added" if after else None
    return "replaced" if after else "removed"


def redact(changes: Mapping[str, Any] | None, private: Iterable[str]) -> dict[str, Any] | None:
    """``changes`` with the private fields reduced to their names (``_private``, sorted)
    and file fields to what happened to the file (``_files``). A field whose value did
    not change is left out. Applying it twice gives the same result."""
    if changes is None or not isinstance(changes, Mapping):
        return None
    private = frozenset(private)
    out: dict[str, Any] = {}
    hidden: set[str] = set()
    files: dict[str, str] = {}
    marked = changes.get(PRIVATE)
    if isinstance(marked, list):
        hidden.update(str(f) for f in marked)
    marked_files = changes.get(FILES)
    if isinstance(marked_files, Mapping):
        files.update({str(k): str(v) for k, v in marked_files.items()})
    for key, value in changes.items():
        if key in (PRIVATE, FILES):
            continue
        if key not in private:
            out[key] = value
            continue
        before, after = _pair(value)
        if before == after:
            continue
        hidden.add(key)
        if key.endswith("_key"):
            status = file_status(before, after)
            if status:
                files[key] = status
    if hidden:
        out[PRIVATE] = sorted(hidden)
    if files:
        out[FILES] = dict(sorted(files.items()))
    return out


def visible_changes(
    entity_type: str | None,
    changes: Mapping[str, Any] | None,
    gettext: Gettext,
    action: str | None = None,
    *,
    superadmin: bool = False,
) -> dict[str, Any] | None:
    """What a reader may show of an entry's ``changes``: a plain new dict (never the
    row's own) where a private field is ``[before, after]`` with the locale text instead
    of the values («приховано»; for a file «файл додано / замінено / видалено»), so the
    existing templates print it as any other field. Values an old row still holds are
    masked the same way. The field ``is_superadmin`` is shown to the super-administrator
    alone (``superadmin``; see ``app/core/audit/visibility.py``)."""
    if changes is None or not isinstance(changes, Mapping):
        return None
    return _visible(entity_type, changes, gettext, action, superadmin=superadmin)[0]


def _visible(
    entity_type: str | None,
    changes: Mapping[str, Any],
    gettext: Gettext,
    action: str | None,
    *,
    superadmin: bool,
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """``visible_changes`` and the private fields without a file among them."""
    changes = without_flag(entity_type, changes, superadmin)
    fields = private_fields(entity_type)
    if action == PURGE and not keeps_values(entity_type):
        # Every field a removed record had is private, whatever its table says: what an
        # older version stored as ``[value, None]``. Counts of a job are ``[None, n]``.
        fields = fields | {
            k
            for k, v in changes.items()
            if not k.startswith("_")
            and isinstance(v, list | tuple)
            and len(v) == 2
            and v[1] is None
        }
    red = redact(changes, fields) or {}
    # The title of a removed record is read where the entry is named (``labels``).
    out = {k: v for k, v in red.items() if k not in (PRIVATE, FILES, TITLE)}
    files = red.get(FILES) or {}
    hidden = gettext(HIDDEN)
    private: list[str] = []
    for field in red.get(PRIVATE) or []:
        if field in files:
            continue
        private.append(field)
        if action == "create":
            out[field] = [None, hidden]
        elif action == PURGE:
            out[field] = [hidden, None]
        else:
            out[field] = [hidden, hidden]
    for field, status in files.items():
        out[field] = [None, gettext(FILE_TEXTS.get(status, HIDDEN))]
    # A file field that is not private still never shows its storage key.
    for field in [k for k in out if k.endswith("_key") and k not in files]:
        before, after = _pair(out[field])
        status = file_status(before, after)
        if status is None:
            del out[field]
        else:
            out[field] = [None, gettext(FILE_TEXTS[status])]
    if action == REDACT and isinstance(out.get("fields"), list):
        # The fields a one-time redaction emptied, as one text: a list of exactly two
        # would read as a [before, after] pair.
        out["fields"] = ", ".join(str(f) for f in out["fields"])
    return out, tuple(private)


@dataclass(frozen=True)
class AuditEntry:
    """A read-only view of an ``audit_log`` row with ``changes`` made visible. Readers
    hand this to templates and the API instead of the ORM row (``audit_log`` is
    append-only: assigning to a row's ``changes`` would make a flush try an UPDATE)."""

    id: str
    club_id: str | None
    created_at: datetime
    actor_id: str | None
    actor_name: str | None
    action: str
    entity_type: str
    entity_id: str | None
    changes: dict[str, Any] | None
    summary: str | None
    ip: str | None
    # The private fields in ``changes`` (their values masked), for the line «Без значень».
    private: tuple[str, ...] = ()


def visible_entry(row: Any, gettext: Gettext, *, superadmin: bool = False) -> AuditEntry:
    """``row`` as a reader shows it; ``superadmin``: the viewer is the super-administrator
    (anybody else never sees the field ``is_superadmin``)."""
    changes: dict[str, Any] | None = None
    private: tuple[str, ...] = ()
    if isinstance(row.changes, Mapping):
        changes, private = _visible(
            row.entity_type, row.changes, gettext, row.action, superadmin=superadmin
        )
    return AuditEntry(
        id=row.id,
        club_id=row.club_id,
        created_at=row.created_at,
        actor_id=row.actor_id,
        actor_name=row.actor_name,
        action=row.action,
        entity_type=row.entity_type,
        entity_id=row.entity_id,
        changes=changes,
        summary=row.summary,
        ip=row.ip,
        private=private,
    )
