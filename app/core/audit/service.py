"""Automatic, field-level audit trail.

Any mapped class with ``__audited__ = True`` gets an ``audit_log`` row for every insert,
update, soft delete/restore and hard delete (purge), written in the same transaction.
Fields listed in ``__audit_exclude__`` are never recorded (e.g. password hashes). Fields
listed in ``__audit_private__`` (medical details, free text about a person) are recorded as
changed without any value (see ``app/core/audit/privacy.py``).
"""

from __future__ import annotations

import enum
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from app.core.audit.privacy import private_fields, redact
from app.core.context import Actor, current_actor
from app.core.db import utcnow
from app.core.ids import new_id
from app.core.models import AuditLog

IGNORED_FIELDS = frozenset({"updated_at", "updated_by", "created_at", "created_by", "deleted_by"})

# ---- one action over many records --------------------------------------------------------

BATCH_PREFIX = "batch:"  # the summary of an entry that is part of a bulk action
_BATCH = "audit.batch"  # session.info: the ``AuditBatch`` being written


@dataclass
class AuditBatch:
    """A bulk action being written: the entry about the whole of it, and the rows the
    code describes in its own entries right now (tables, the column that names whose row
    it is, and whose rows are meant)."""

    entity_type: str
    entity_id: str
    described: tuple[frozenset[str], str, frozenset[str]] | None = None

    @property
    def mark(self) -> str:
        return f"{BATCH_PREFIX}{self.entity_type}:{self.entity_id}"

    def describes(self, obj: Any) -> bool:
        if self.described is None:
            return False
        tables, column, values = self.described
        return _entity_type(obj) in tables and str(getattr(obj, column, "")) in values


@contextmanager
def audit_batch(session: Session, entity_type: str, entity_id: str) -> Iterator[AuditBatch]:
    """The entries written inside belong to one bulk action: an entry without a summary
    of its own gets a link to the entry about the whole action (``entity_type`` and
    ``entity_id`` of it), which the caller writes himself, outside the block."""
    session.flush()  # what was changed before is not part of it
    outer = session.info.get(_BATCH)
    batch = AuditBatch(entity_type, entity_id)
    session.info[_BATCH] = batch
    try:
        yield batch
        session.flush()
    finally:
        if outer is None:
            session.info.pop(_BATCH, None)
        else:
            session.info[_BATCH] = outer


@contextmanager
def described_by_hand(
    session: Session, *tables: str, column: str, values: Iterable[str]
) -> Iterator[None]:
    """Inside an ``audit_batch``: the rows of ``tables`` that belong to one of ``values``
    (``column``: "athlete_id") and are written here get no entry of their own, because the
    caller records the change of each record himself, before and after (one entry about
    the athlete instead of one per membership row). A row of anybody else is written to
    the journal as always."""
    batch = session.info.get(_BATCH)
    if not isinstance(batch, AuditBatch):
        raise RuntimeError("described_by_hand is for the inside of an audit_batch")
    session.flush()
    before, batch.described = batch.described, (frozenset(tables), column, frozenset(values))
    try:
        yield
        session.flush()
    finally:
        batch.described = before


def _batch_of(session: Session) -> AuditBatch | None:
    found = session.info.get(_BATCH)
    return found if isinstance(found, AuditBatch) else None


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, bytes):
        return "<binary>"
    return value


def _entity_type(obj: Any) -> str:
    return str(obj.__tablename__)


def _entity_id(obj: Any) -> str:
    pk = inspect(obj).mapper.primary_key_from_instance(obj)
    return ":".join(str(v) for v in pk)


def _columns(obj: Any) -> list[str]:
    excluded: frozenset[str] = getattr(obj, "__audit_exclude__", frozenset())
    return [
        a.key
        for a in inspect(obj).mapper.column_attrs
        if a.key not in excluded and a.key not in IGNORED_FIELDS
    ]


def _diff_dirty(obj: Any) -> dict[str, list[Any]]:
    state = inspect(obj)
    changes: dict[str, list[Any]] = {}
    for key in _columns(obj):
        hist = state.attrs[key].history
        if not hist.has_changes():
            continue
        before = hist.deleted[0] if hist.deleted else None
        after = hist.added[0] if hist.added else None
        if before != after:
            changes[key] = [_jsonable(before), _jsonable(after)]
    return changes


def _snapshot(obj: Any) -> dict[str, list[Any]]:
    return {k: [None, _jsonable(getattr(obj, k))] for k in _columns(obj)}


def actor_for(session: Session) -> Actor:
    """The request actor bound to the session (see deps), else the contextvar actor."""
    bound = session.info.get("actor")
    return bound if isinstance(bound, Actor) else current_actor()


def bind_actor(session: Session, actor: Actor) -> None:
    session.info["actor"] = actor


def _make_row(action: str, obj: Any, changes: dict[str, Any] | None, actor: Actor) -> AuditLog:
    private: frozenset[str] = getattr(obj, "__audit_private__", frozenset())
    if private:
        changes = redact(changes, private)
    return AuditLog(
        id=new_id(),
        club_id=getattr(obj, "club_id", None) or actor.club_id,
        actor_id=actor.user_id,
        actor_name=actor.display_name,
        action=action,
        entity_type=_entity_type(obj),
        entity_id=_entity_id(obj),
        changes=changes,
        ip=actor.ip,
        created_at=utcnow(),
    )


def _before_flush(session: Session, _ctx: Any, _instances: Any) -> None:
    actor = actor_for(session)
    rows: list[AuditLog] = []
    batch = _batch_of(session)

    def note(row: AuditLog, obj: Any) -> None:
        if batch is not None:
            if batch.describes(obj):
                return
            row.summary = batch.mark
        rows.append(row)

    for obj in list(session.new):
        if not getattr(obj, "__audited__", False):
            continue
        if hasattr(obj, "id") and getattr(obj, "id", None) is None:
            obj.id = new_id()
        if hasattr(obj, "created_by") and obj.created_by is None:
            obj.created_by = actor.user_id
        if hasattr(obj, "updated_by"):
            obj.updated_by = actor.user_id
        note(_make_row("create", obj, _snapshot(obj), actor), obj)

    for obj in list(session.dirty):
        if not getattr(obj, "__audited__", False) or not session.is_modified(obj):
            continue
        changes = _diff_dirty(obj)
        if not changes:
            continue
        action = "update"
        if "deleted_at" in changes:
            before, after = changes["deleted_at"]
            if before is None and after is not None:
                action = "delete"
                if hasattr(obj, "deleted_by"):
                    obj.deleted_by = actor.user_id
            elif before is not None and after is None:
                action = "restore"
                if hasattr(obj, "deleted_by"):
                    obj.deleted_by = None
        if hasattr(obj, "updated_by"):
            obj.updated_by = actor.user_id
        note(_make_row(action, obj, changes, actor), obj)

    for obj in list(session.deleted):
        if not getattr(obj, "__audited__", False):
            continue
        removed = {k: [v[1], None] for k, v in _snapshot(obj).items()}
        note(_make_row("purge", obj, removed, actor), obj)

    for row in rows:
        session.add(row)


def record(
    session: Session,
    action: str,
    entity_type: str,
    entity_id: str | None = None,
    *,
    summary: str | None = None,
    changes: dict[str, Any] | None = None,
    club_id: str | None = None,
) -> None:
    """Explicit audit entry for non-CRUD events: login, logout, export, approve, backup...
    The private fields of the table named ``entity_type`` are kept to their names, as
    the hook keeps them (proposals, approvals and rejections of change requests)."""
    actor = actor_for(session)
    private = private_fields(entity_type)
    if private:
        changes = redact(changes, private)
    batch = _batch_of(session)
    if batch is not None and summary is None:
        summary = batch.mark
    session.add(
        AuditLog(
            id=new_id(),
            club_id=club_id or actor.club_id,
            actor_id=actor.user_id,
            actor_name=actor.display_name,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            changes=changes,
            summary=summary,
            ip=actor.ip,
            created_at=utcnow(),
        )
    )


_installed = False


def install_audit_hooks() -> None:
    global _installed
    if _installed:
        return
    event.listen(Session, "before_flush", _before_flush)
    _installed = True
