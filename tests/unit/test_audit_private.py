"""Q13: the rule of private audit fields (``app/core/audit/privacy.py``) and the one-time
migration ``core_0011`` that removes the values old rows still hold."""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DatabaseError

from app.core import migrate
from app.core.audit.privacy import private_fields, redact, visible_changes
from app.core.ids import new_id
from tests.conftest import make_settings

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "migrations" / "versions" / "core_0011_audit_private.py"
TEXTS = {
    "audit.private.hidden": "hidden",
    "audit.private.file_added": "file added",
    "audit.private.file_replaced": "file replaced",
    "audit.private.file_removed": "file removed",
}


def _t(key: str) -> str:
    return TEXTS[key]


def _migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("core_0011_audit_private", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_models() -> None:
    import app.modules.athletes.models
    import app.modules.insurance.models
    import app.modules.medical.models
    import app.modules.restrictions.models  # noqa: F401


# ---- the rule ---------------------------------------------------------------------------


def test_private_fields_are_exactly_the_ones_of_the_decision() -> None:
    _load_models()
    assert private_fields("medical_certificate") == {"issuer", "note", "file_key"}
    assert private_fields("restriction") == {"title", "note"}
    assert private_fields("athlete") == {"notes"}
    assert private_fields("athlete_weight") == {"note"}
    assert private_fields("insurance_policy") == {"notes"}
    assert private_fields("member_club") == frozenset()  # a club's notes are not a person's
    assert private_fields("user") == frozenset()
    assert private_fields("athlete.identity") == frozenset()  # not a table
    assert private_fields(None) == frozenset()


def test_redact_keeps_names_and_file_events_and_is_idempotent() -> None:
    private = frozenset({"note", "file_key", "issuer"})
    changes = {
        "note": ["a", "b"],
        "issuer": [None, None],  # nothing changed: nothing to name
        "file_key": ["k1", "k2"],
        "valid_until": ["2026-01-01", "2027-01-01"],
    }
    out = redact(changes, private)
    assert out == {
        "valid_until": ["2026-01-01", "2027-01-01"],
        "_private": ["file_key", "note"],
        "_files": {"file_key": "replaced"},
    }
    assert redact(out, private) == out
    assert changes["note"] == ["a", "b"]  # the input is not changed
    assert redact({"file_key": [None, "k"]}, private) == {
        "_private": ["file_key"],
        "_files": {"file_key": "added"},
    }
    assert redact({"file_key": ["k", None]}, private) == {
        "_private": ["file_key"],
        "_files": {"file_key": "removed"},
    }
    # A single value (an explicit entry) counts as the value after.
    assert redact({"note": "x", "rows": 3}, private) == {"rows": 3, "_private": ["note"]}
    assert redact(None, private) is None
    assert redact({"a": [1, 2]}, frozenset()) == {"a": [1, 2]}


def test_visible_changes_turn_markers_and_old_values_into_texts() -> None:
    _load_models()
    stored = {"_private": ["file_key", "note"], "_files": {"file_key": "replaced"}}
    assert visible_changes("medical_certificate", stored, _t, "update") == {
        "note": ["hidden", "hidden"],
        "file_key": [None, "file replaced"],
    }
    old = {"title": [None, "knee"], "level": [None, "limited"]}
    assert visible_changes("restriction", old, _t, "create") == {
        "level": [None, "limited"],
        "title": [None, "hidden"],
    }
    assert visible_changes("restriction", {"note": ["x", None]}, _t, "purge") == {
        "note": ["hidden", None]
    }
    # Markers are shown even for a table that is not private (any more).
    assert visible_changes("user", {"_private": ["x"]}, _t) == {"x": ["hidden", "hidden"]}
    assert visible_changes("user", {"display_name": ["A", "B"]}, _t) == {"display_name": ["A", "B"]}
    assert visible_changes("user", None, _t) is None
    # The entry of the one-time redaction: its fields as one text, not a pair.
    stored_redact = {"rows": 7, "fields": ["athlete.notes", "restriction.title"]}
    assert visible_changes("audit_log", stored_redact, _t, "redact") == {
        "rows": 7,
        "fields": "athlete.notes, restriction.title",
    }
    assert stored_redact["fields"] == ["athlete.notes", "restriction.title"]  # not mutated


def test_migration_keeps_a_frozen_copy_of_the_rule() -> None:
    _load_models()
    m = _migration()
    assert {t: private_fields(t) for t in m.PRIVATE} == m.PRIVATE
    samples: list[dict[str, Any]] = [
        {"note": ["a", "b"], "file_key": ["k1", None], "x": 1},
        {"_private": ["note"], "note": [None, "late"], "_files": {"file_key": "added"}},
        {"title": "t", "issuer": [None, None]},
        {},
    ]
    for private in m.PRIVATE.values():
        for sample in samples:
            assert m.redact(sample, private) == redact(sample, private)


# ---- the migration ----------------------------------------------------------------------


def _insert(conn: Any, club_id: str, entity_type: str, action: str, changes: Any) -> str:
    row_id = new_id()
    conn.execute(
        text(
            "INSERT INTO audit_log (id, club_id, actor_id, actor_name, action, entity_type,"
            " entity_id, changes, summary, ip, created_at) VALUES (:id, :club, :actor,"
            " :name, :action, :et, :eid, :changes, :summary, :ip, :at)"
        ),
        {
            "id": row_id,
            "club": club_id,
            "actor": "01ACTOR0000000000000000000",
            "name": "Old Admin",
            "action": action,
            "et": entity_type,
            "eid": "01ENTITY000000000000000000",
            "changes": None if changes is None else json.dumps(changes),
            "summary": "change_request:01X" if action == "propose" else None,
            "ip": "127.0.0.1",
            "at": datetime(2026, 3, 1, 9, 30, tzinfo=UTC).isoformat(),
        },
    )
    return row_id


# "changes" is the 8th column (index 7)
SELECT_ALL = (
    "SELECT id, club_id, actor_id, actor_name, action, entity_type, entity_id, changes,"
    " summary, ip, created_at FROM audit_log ORDER BY id"
)


def _all(engine: Any) -> dict[str, tuple[Any, ...]]:
    with engine.connect() as conn:
        rows = conn.execute(text(SELECT_ALL)).all()
    return {r.id: tuple(r) for r in rows}


def test_migration_removes_old_private_values_once_and_keeps_the_guards(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    command.upgrade(cfg, "heads")
    command.downgrade(cfg, "core_0010")  # the database as it was before this revision
    engine = create_engine(settings.db_url)

    with engine.begin() as conn:
        cert = _insert(
            conn,
            "club-a",
            "medical_certificate",
            "update",
            {
                "note": ["OLD-A", "OLD-B"],
                "file_key": ["club-a/medical/x.jpg", "club-a/medical/y.jpg"],
                "valid_until": ["2026-01-01", "2027-01-01"],
            },
        )
        restriction = _insert(
            conn,
            "club-b",
            "restriction",
            "create",
            {"title": [None, "OLD-KNEE"], "note": [None, None], "level": [None, "limited"]},
        )
        proposed = {"notes": [None, "OLD-NOTES"], "city": [None, "X"]}
        proposal = _insert(conn, "club-b", "athlete", "propose", proposed)
        weight = _insert(conn, "club-a", "athlete_weight", "purge", {"note": ["OLD-W", None]})
        policy = _insert(conn, "club-a", "insurance_policy", "update", {"notes": ["P1", "P2"]})
        untouched = _insert(conn, "club-a", "athlete", "update", {"city": ["A", "B"]})
        other = _insert(conn, "club-a", "member_club", "update", {"notes": ["keep", "this"]})
        empty = _insert(conn, "club-a", "athlete", "delete", None)
        # An athlete created without notes: the empty key goes, but nothing was removed.
        no_notes = _insert(
            conn, "club-c", "athlete", "create", {"notes": [None, None], "city": [None, "Y"]}
        )

    before = _all(engine)
    command.upgrade(cfg, "heads")
    after = _all(engine)

    for row_id in (untouched, other, empty):
        assert after[row_id] == before[row_id]
    for row_id in (cert, restriction, proposal, weight, policy):
        old, new = before[row_id], after[row_id]
        assert old[:7] == new[:7] and old[8:] == new[8:]  # only "changes" differs
        assert "OLD" not in new[7] and "P1" not in new[7] and ".jpg" not in new[7]

    def changes(row_id: str) -> Any:
        value = after[row_id][7]
        return json.loads(value) if isinstance(value, str) else value

    assert changes(cert) == {
        "valid_until": ["2026-01-01", "2027-01-01"],
        "_private": ["file_key", "note"],
        "_files": {"file_key": "replaced"},
    }
    assert changes(restriction) == {"level": [None, "limited"], "_private": ["title"]}
    assert changes(proposal) == {"city": [None, "X"], "_private": ["notes"]}
    assert changes(weight) == {"_private": ["note"]}
    assert changes(policy) == {"_private": ["notes"]}
    assert changes(no_notes) == {"city": [None, "Y"]}

    # One "redact" entry per club, in that club's own log (never a system entry every
    # club would see); a field stored only as [None, None] held nothing and is neither
    # named nor counted, so club-c, whose only row held nothing, gets no entry.
    redacts = {r[1]: r for r in after.values() if r[4] == "redact"}
    assert set(redacts) == {"club-a", "club-b"}
    for row in redacts.values():
        assert row[2] is None and row[3] is None and row[5] == "audit_log"  # system actor
    assert json.loads(redacts["club-a"][7]) == {
        "rows": 3,
        "fields": [
            "athlete_weight.note",
            "insurance_policy.notes",
            "medical_certificate.file_key",
            "medical_certificate.note",
        ],
    }
    assert json.loads(redacts["club-b"][7]) == {
        "rows": 2,
        "fields": ["athlete.notes", "restriction.title"],
    }

    # The table is append-only again.
    with engine.connect() as conn:
        with pytest.raises(DatabaseError):
            conn.execute(text("UPDATE audit_log SET action = 'x'"))
        conn.rollback()
        with pytest.raises(DatabaseError):
            conn.execute(text("DELETE FROM audit_log"))
        conn.rollback()

    # A second run changes nothing and records nothing.
    command.downgrade(cfg, "core_0010")
    command.upgrade(cfg, "heads")
    assert _all(engine) == after
    engine.dispose()


# ---- after QA: the PostgreSQL branch (CI runs SQLite only) --------------------------------


def _load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeOp:
    """Records the SQL a migration hands to ``op.execute`` for a given dialect."""

    def __init__(self, dialect: str) -> None:
        self.sql: list[str] = []
        self._bind = type("Bind", (), {"dialect": type("D", (), {"name": dialect})()})()

    def execute(self, statement: str) -> None:
        self.sql.append(statement)

    def get_bind(self) -> Any:
        return self._bind


@pytest.mark.parametrize("dialect", ["postgresql", "sqlite"])
def test_migration_recreates_the_update_guard_as_core_0001_does(
    dialect: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    m = _migration()
    first = _load(ROOT / "migrations" / "versions" / "core_0001_core_schema.py", "core_0001")
    fake_first, fake_m = _FakeOp(dialect), _FakeOp(dialect)
    monkeypatch.setattr(first, "op", fake_first)
    monkeypatch.setattr(m, "op", fake_m)

    first._create_audit_guards()
    first._drop_audit_guards()
    m._drop_update_guard(dialect)
    m._create_update_guard(dialect)
    dropped, created = fake_m.sql
    assert created in fake_first.sql  # the very statement core_0001 runs
    assert dropped in fake_first.sql
    if dialect == "postgresql":
        # Only the trigger is dropped; the function it calls stays.
        assert "FUNCTION" not in dropped and "BEFORE UPDATE OR DELETE" in created
    else:
        assert "no_update" in dropped and "BEFORE UPDATE" in created


def test_migration_statements_compile_for_postgresql() -> None:
    from sqlalchemy import bindparam, insert, select, update
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.types import JSON

    m = _migration()
    audit = m._audit
    pg = postgresql.dialect()
    statements = [
        select(audit.c.id, audit.c.club_id, audit.c.entity_type, audit.c.changes)
        .where(audit.c.entity_type.in_(sorted(m.PRIVATE)), audit.c.id > "")
        .order_by(audit.c.id)
        .limit(m.BATCH),
        update(audit)
        .where(audit.c.id == bindparam("row_id"))
        .values(changes=bindparam("new_changes", type_=JSON())),
        insert(audit).values(id="x", action="redact", entity_type="audit_log"),
    ]
    for statement in statements:
        assert str(statement.compile(dialect=pg))


# ---- after the independent review ---------------------------------------------------------


def test_migration_pages_through_batches_without_skipping_or_repeating_a_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BATCH = 2 over 11 rows of mixed entity types: every private row is rewritten
    exactly once and the keyset paging reaches the last one."""
    from sqlalchemy import event

    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    command.upgrade(cfg, "heads")
    command.downgrade(cfg, "core_0010")
    engine = create_engine(settings.db_url)

    held: list[str] = []
    with engine.begin() as conn:
        for i in range(7):
            held.append(_insert(conn, "club-a", "athlete", "update", {"notes": [f"OLD{i}", "N"]}))
            if i % 2:
                _insert(conn, "club-a", "member_club", "update", {"notes": ["keep", "it"]})
        done = _insert(conn, "club-a", "restriction", "update", {"_private": ["title"]})

    m = _migration()
    monkeypatch.setattr(m, "BATCH", 2)
    updated: list[str] = []
    selects: list[int] = []

    def spy(conn: Any, cursor: Any, statement: str, params: Any, context: Any, many: bool) -> None:
        if statement.lstrip().upper().startswith("UPDATE AUDIT_LOG"):
            rows = params if many else [params]
            updated.extend(p[-1] for p in rows)
        elif statement.lstrip().upper().startswith("SELECT"):
            selects.append(1)

    event.listen(engine, "before_cursor_execute", spy)

    class Op:
        def __init__(self, conn: Any) -> None:
            self.conn = conn

        def get_bind(self) -> Any:
            return self.conn

        def execute(self, sql: str) -> None:
            self.conn.execute(text(sql))

    with engine.begin() as conn:
        monkeypatch.setattr(m, "op", Op(conn))
        m.upgrade()
    event.remove(engine, "before_cursor_execute", spy)

    assert sorted(updated) == sorted(held)  # each held row once, the marked one never
    assert len(selects) >= 5  # 8 private rows in batches of 2, plus the empty last page
    after = _all(engine)
    for row_id in held:
        assert "OLD" not in after[row_id][7]
    assert json.loads(after[done][7]) == {"_private": ["title"]}
    redacts = [r for r in after.values() if r[4] == "redact"]
    assert len(redacts) == 1
    assert json.loads(redacts[0][7]) == {"rows": 7, "fields": ["athlete.notes"]}
    with engine.connect() as conn, pytest.raises(DatabaseError):
        conn.execute(text("UPDATE audit_log SET action = 'x'"))
    engine.dispose()


def test_the_change_log_names_the_fields_of_a_redact_entry_in_words() -> None:
    from types import SimpleNamespace

    from app.core.admin.audit_view import AuditView

    catalog = {
        "audit.private.field.rows": "Rows cleared",
        "audit.private.field.fields": "Fields without values",
        "athletes.field.notes": "Notes",
    }
    view = AuditView(SimpleNamespace(catalog=catalog), str, str)  # type: ignore[arg-type]
    assert view.label("audit_log", "rows") == "Rows cleared"
    assert view.label("audit_log", "fields") == "Fields without values"
    # Another entry with a column of the same name keeps the column name.
    assert view.label("training_plan", "rows") == "rows"
    assert view.label("athlete", "notes") == "Notes"
