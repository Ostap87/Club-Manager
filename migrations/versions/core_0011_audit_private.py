"""audit log: remove the stored values of medical details and personal notes (Q13)

One-time rewrite of the old ``audit_log`` rows of the five entity types whose fields are
now ``__audit_private__``: the values of those fields are removed and the rows get the
``_private`` / ``_files`` markers new rows have. Nothing else of a row changes. The
append-only UPDATE guard is dropped for the rewrite and created again exactly as
``core_0001`` creates it. One ``redact`` entry per club records how many of the club's
rows were rewritten.

Values that are removed cannot be restored; earlier backups still hold them.

Revision ID: core_0011
Revises: core_0010
Create Date: 2026-12-17 12:00:00
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from alembic import op
from ulid import ULID

revision: str = "core_0011"
down_revision: str | Sequence[str] | None = "core_0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy of ``__audit_private__`` of the models at this revision (a later change of a
# model must not change what this migration did). tests/unit/test_audit_private.py
# checks that it matches the models.
PRIVATE: dict[str, frozenset[str]] = {
    "medical_certificate": frozenset({"issuer", "note", "file_key"}),
    "restriction": frozenset({"title", "note"}),
    "athlete": frozenset({"notes"}),
    "athlete_weight": frozenset({"note"}),
    "insurance_policy": frozenset({"notes"}),
}
BATCH = 500

_audit = sa.table(
    "audit_log",
    sa.column("id", sa.String(26)),
    sa.column("club_id", sa.String(26)),
    sa.column("actor_id", sa.String(26)),
    sa.column("actor_name", sa.String(200)),
    sa.column("action", sa.String(32)),
    sa.column("entity_type", sa.String(64)),
    sa.column("entity_id", sa.String(64)),
    sa.column("changes", sa.JSON()),
    sa.column("summary", sa.Text()),
    sa.column("ip", sa.String(64)),
    sa.column("created_at", sa.DateTime(timezone=True)),
)


def _pair(value: Any) -> tuple[Any, Any]:
    if isinstance(value, list | tuple) and len(value) == 2:
        return value[0], value[1]
    return None, value


def _file_status(before: Any, after: Any) -> str | None:
    if before == after:
        return None
    if not before:
        return "added" if after else None
    return "replaced" if after else "removed"


def redact(changes: Any, private: frozenset[str]) -> Any:
    """Frozen copy of ``app.core.audit.privacy.redact`` (same output, checked by a test)."""
    if changes is None or not isinstance(changes, Mapping):
        return changes
    out: dict[str, Any] = {}
    hidden: set[str] = set()
    files: dict[str, str] = {}
    marked = changes.get("_private")
    if isinstance(marked, list):
        hidden.update(str(f) for f in marked)
    marked_files = changes.get("_files")
    if isinstance(marked_files, Mapping):
        files.update({str(k): str(v) for k, v in marked_files.items()})
    for key, value in changes.items():
        if key in ("_private", "_files"):
            continue
        if key not in private:
            out[key] = value
            continue
        before, after = _pair(value)
        if before == after:
            continue
        hidden.add(key)
        if key.endswith("_key"):
            status = _file_status(before, after)
            if status:
                files[key] = status
    if hidden:
        out["_private"] = sorted(hidden)
    if files:
        out["_files"] = dict(sorted(files.items()))
    return out


def _drop_update_guard(dialect: str) -> None:
    if dialect == "sqlite":
        op.execute("DROP TRIGGER IF EXISTS audit_log_no_update")
    elif dialect == "postgresql":
        # One trigger guards UPDATE and DELETE; the function stays.
        op.execute("DROP TRIGGER IF EXISTS audit_log_append_only ON audit_log")


def _create_update_guard(dialect: str) -> None:
    """Exactly as ``core_0001_core_schema._create_audit_guards`` creates it."""
    if dialect == "sqlite":
        op.execute(
            "CREATE TRIGGER audit_log_no_update BEFORE UPDATE ON audit_log "
            "BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END"
        )
    elif dialect == "postgresql":
        op.execute(
            "CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE ON audit_log "
            "FOR EACH ROW EXECUTE FUNCTION audit_log_append_only()"
        )


def _held_value(value: Any) -> bool:
    """The stored entry of a private field still holds a value (not only ``None``)."""
    return any(v is not None for v in _pair(value))


def _rewrite(bind: sa.Connection) -> dict[str | None, tuple[int, list[str]]]:
    """Rewrite the rows whose ``changes`` differ from the redacted form, BATCH rows at a
    time (keyset on the id, so the table is never loaded whole). Returns, per club, the
    rows that held a private value and the fields ("table.field") whose values were
    removed. A row whose private field was stored only as ``[None, None]`` (an athlete
    created without notes) is rewritten to the shape new rows have, but it held nothing:
    it is neither counted nor named."""
    rows: dict[str | None, int] = {}
    fields: dict[str | None, set[str]] = {}
    last = ""
    update = (
        sa.update(_audit)
        .where(_audit.c.id == sa.bindparam("row_id"))
        .values(changes=sa.bindparam("new_changes", type_=sa.JSON()))
    )
    while True:
        batch = bind.execute(
            sa.select(_audit.c.id, _audit.c.club_id, _audit.c.entity_type, _audit.c.changes)
            .where(_audit.c.entity_type.in_(sorted(PRIVATE)), _audit.c.id > last)
            .order_by(_audit.c.id)
            .limit(BATCH)
        ).all()
        if not batch:
            break
        last = batch[-1].id
        params: list[dict[str, Any]] = []
        for row in batch:
            private = PRIVATE[row.entity_type]
            new = redact(row.changes, private)
            if new == row.changes:
                continue
            params.append({"row_id": row.id, "new_changes": new})
            held = {
                f"{row.entity_type}.{k}"
                for k, v in row.changes.items()
                if k in private and _held_value(v)
            }
            if held:
                rows[row.club_id] = rows.get(row.club_id, 0) + 1
                fields.setdefault(row.club_id, set()).update(held)
        if params:
            bind.execute(update, params)
    return {club: (n, sorted(fields[club])) for club, n in rows.items()}


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    _drop_update_guard(dialect)
    per_club = _rewrite(bind)
    _create_update_guard(dialect)
    # One "redact" entry per club whose entries held a private value, in that club's own log
    # (an entry without a club would be shown to every club of the installation, and its
    # counts would tell one club about the medical entries of another). Nothing was
    # removed -> no entry, so a second run records nothing either.
    now = datetime.now(UTC)
    for club_id in sorted(per_club, key=lambda c: c or ""):
        rows, fields = per_club[club_id]
        bind.execute(
            sa.insert(_audit).values(
                id=str(ULID()),  # not app.core.ids: a migration stays frozen
                club_id=club_id,
                actor_id=None,
                actor_name=None,
                action="redact",
                entity_type="audit_log",
                entity_id=None,
                changes={"rows": rows, "fields": fields},
                summary=None,
                ip=None,
                created_at=now,
            )
        )


def downgrade() -> None:
    # Nothing to undo: the removed values cannot be restored (earlier backups hold them).
    pass
