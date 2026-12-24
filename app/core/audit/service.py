"""Automatic, field-level audit trail.

Any mapped class with ``__audited__ = True`` gets an ``audit_log`` row for every insert,
update, soft delete/restore and hard delete (purge), written in the same transaction: the
entry is stored exactly when the change is. The entry of a purge is no copy of the record
(``_removed``): which record it was, the names of the fields that were filled, no value;
only a right or a setting (``__audit_keep_values__``) keeps what it was.
A many-to-many list of such a class (a relationship with ``secondary``) is part of its
entry, as the ids before and after.
A statement that goes past the ORM (``update(Model)``, ``insert(table)``) is not seen here:
its code calls ``record`` itself (``tests/unit/test_audit_coverage.py`` lists every one).
Fields listed in ``__audit_exclude__`` are never recorded (e.g. password hashes). Fields
listed in ``__audit_private__`` (medical details, free text about a person) are recorded as
changed without any value (see ``app/core/audit/privacy.py``).
"""

from __future__ import annotations

import enum
import logging
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from fastapi import Request, Response
from sqlalchemy import event, inspect, select
from sqlalchemy.orm import Session

from app.core.audit.kinds import is_important
from app.core.audit.labels import HIDDEN_COLUMNS, record_title
from app.core.audit.privacy import FILES, PRIVATE, TITLE, private_fields, redact
from app.core.context import Actor, current_actor
from app.core.db import savepoint, utcnow
from app.core.ids import new_id
from app.core.models import AuditLog, Club

log = logging.getLogger(__name__)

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
    if isinstance(value, time):
        return value.strftime("%H:%M")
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


def linked_lists(mapper: Any) -> list[str]:
    """The many-to-many lists of a mapped class that are written through it."""
    return [r.key for r in mapper.relationships if r.secondary is not None and not r.viewonly]


def _ids(objs: Iterable[Any]) -> list[str]:
    return sorted(_entity_id(o) for o in objs if o is not None)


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
    for key in linked_lists(state.mapper):
        hist = state.attrs[key].history
        if hist.added or hist.deleted:
            kept = list(hist.unchanged or ())
            old, new = _ids([*kept, *hist.deleted]), _ids([*kept, *hist.added])
            if old != new:
                changes[key] = [old, new]
    return changes


def _snapshot(obj: Any) -> dict[str, list[Any]]:
    state = inspect(obj)
    out = {k: [None, _jsonable(getattr(obj, k))] for k in _columns(obj)}
    for key in linked_lists(state.mapper):
        # What is loaded: a removal must not read the lists only to name them.
        if key in state.dict and (ids := _ids(state.dict[key] or ())):
            out[key] = [None, ids]
    return out


def _removed(session: Session, obj: Any) -> dict[str, Any]:
    """What the entry of a removal for good keeps of the record: its title (the person's
    name, so that the entry can be found), the names of the fields that were filled and,
    for a stored file, that it was removed. Never a value: the record is removed so that
    it is gone, and its entry stays in the log for the longer term. Read before the row
    goes, in the flush that deletes it. A right or a setting that goes back to its default
    (``__audit_keep_values__``) is not a person's record: the entry says what it was."""
    if getattr(obj, "__audit_keep_values__", False):
        return {k: [value, None] for k, (_before, value) in _snapshot(obj).items()}
    names: list[str] = []
    files: dict[str, str] = {}
    for key, (_before, value) in _snapshot(obj).items():
        if key in HIDDEN_COLUMNS or value in (None, "", [], {}) or value is False:
            continue
        names.append(key)
        if key.endswith("_key"):
            files[key] = "removed"
    out: dict[str, Any] = {}
    try:
        title = record_title(session, _entity_type(obj), _entity_id(obj))
    except Exception:  # a record that cannot name itself is still removed and noted
        title = None
    if title:
        out[TITLE] = title
    if names:
        out[PRIVATE] = sorted(names)
    if files:
        out[FILES] = dict(sorted(files.items()))
    return out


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
    # A club's own row belongs to that club.
    club_id = obj.id if isinstance(obj, Club) else getattr(obj, "club_id", None)
    return AuditLog(
        id=new_id(),
        club_id=club_id or actor.club_id,
        actor_id=actor.user_id,
        actor_name=actor.display_name,
        action=action,
        entity_type=_entity_type(obj),
        entity_id=_entity_id(obj),
        changes=changes,
        ip=actor.ip,
        important=is_important(_entity_type(obj), action, changes),
        created_at=utcnow(),
    )


def record_download(
    session: Session,
    request: Request,
    response: Response,
    entity_type: str,
    entity_id: str | None,
    *,
    drawn: bool = False,
) -> Response:
    """The stored file ``response`` serves was opened or saved by the reader: one entry
    «Завантаження файлу» (no file name), committed here because a page that only reads
    does not commit. There is nothing to record when the file is not there. The browser
    keeps no copy: it would show the document again without asking.

    ``drawn``: a page of the program shows the whole picture (scans of medical documents
    and of policies under review). Drawn there, it is «Перегляд зображення», once a day
    for a person and a document. Only such a page's own route says so: what a request
    tells about itself does not decide anywhere else.

    The document is served also when the entry cannot be written (a locked database):
    the program's log says so, without whose document it is."""
    if response.status_code != 200:
        return response
    response.headers["Cache-Control"] = "no-store"
    action = "view" if drawn and request.headers.get("sec-fetch-dest") == "image" else "download"
    try:
        if action == "view" and _viewed_today(session, entity_type, entity_id):
            return response
        with savepoint(session):
            record(session, action, entity_type, entity_id)
        session.commit()
    except Exception as e:
        session.rollback()
        log.error(
            "Opening of a file (%s) is not in the change log: %s", entity_type, type(e).__name__
        )
    return response


def _viewed_today(session: Session, entity_type: str, entity_id: str | None) -> bool:
    from app.core import clock  # it reads the options, and they this module's models

    actor = actor_for(session)
    if actor.club_id is None:
        return False
    zone = clock.club_timezone(session, actor.club_id)
    # The day of the entries themselves: their moments are of the same clock.
    start = utcnow().astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    seen = select(AuditLog.id).where(
        AuditLog.entity_type == entity_type,
        AuditLog.entity_id == entity_id,
        AuditLog.action == "view",
        AuditLog.actor_id == actor.user_id,
        AuditLog.club_id == actor.club_id,
        AuditLog.created_at >= start.astimezone(UTC),
        # Not a view written by a clock that was ahead.
        AuditLog.created_at < (start + timedelta(days=1)).astimezone(UTC),
    )
    return session.scalar(seen.limit(1)) is not None


def _left_out(obj: Any) -> bool:
    """Not audited, or a mark the program keeps by itself (``prefs.set_pref``)."""
    return not getattr(obj, "__audited__", False) or getattr(obj, "audit_silent", False)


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
        if _left_out(obj):
            continue
        if hasattr(obj, "id") and getattr(obj, "id", None) is None:
            obj.id = new_id()
        if hasattr(obj, "created_by") and obj.created_by is None:
            obj.created_by = actor.user_id
        if hasattr(obj, "updated_by"):
            obj.updated_by = actor.user_id
        note(_make_row("create", obj, _snapshot(obj), actor), obj)

    for obj in list(session.dirty):
        if _left_out(obj) or not session.is_modified(obj):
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
        if _left_out(obj):
            continue
        note(_make_row("purge", obj, _removed(session, obj), actor), obj)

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
            important=is_important(entity_type, action, changes),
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
