"""core_0018 on a database that already has a log: the entries of before get their class,
none goes, and the append-only guards stay, with the one way out for a named old entry.
The class given in SQL is the one ``kinds.is_important`` gives today."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest
from alembic import command
from fastapi import FastAPI

from app.core import migrate
from app.core.audit import kinds
from app.core.audit.labels import entities
from tests.conftest import make_settings

OLD = "2020-01-01 00:00:00.000000"
# Entities and actions that came after the migration: an old log has no entry of theirs.
NEWER = {"personal_data", "membership_batch", "family_invite", "family_relation"}
NEWER_ACTIONS = {"login_new_device", "login_not_mine", "sign_in_restored", "confirm_failed"}
ROWS = {
    "A1": ("update", "athlete", {"phone": ["a", "b"]}, 0),
    "A2": ("update", "athlete", {"consent_given": [False, True]}, 1),
    "A3": ("update", "membership", {"price": ["1", "2"]}, 1),
    "A4": ("login", "user", None, 1),
    "A5": ("2fa_enabled", "user", None, 1),
    "A6": ("export", "athlete", None, 1),
    "A7": ("cloud_connected", "cloud", None, 1),
    "A9": ("mail_shared", "mailbox", None, 1),
    "A10": ("update", "federation_membership", {"fee_paid": [False, True]}, 1),
    "A11": ("update", "federation_membership", {"member_number": ["1", "2"]}, 0),
    "A12": ("telegram_chat_updated", "tg_chat", {"post_user_ids": [[], ["U"]]}, 1),
    "A13": ("download", "tournament", None, 1),
    "A14": ("update", "tournament_request", {"status": ["a", "b"]}, 1),
    "A15": ("update", "membership_payment_details", {"iban": ["a", "b"]}, 1),
    "A8": ("update", "tournament", {"consent_given": [False, True]}, 0),
}


def _seed(db: Path) -> None:
    with sqlite3.connect(db) as c:
        for entry_id, (action, table, changes, _important) in ROWS.items():
            c.execute(
                "INSERT INTO audit_log (id, action, entity_type, changes, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (entry_id, action, table, json.dumps(changes) if changes else None, OLD),
            )


def _refused(c: sqlite3.Connection, sql: str) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        c.execute(sql)


def test_an_existing_log_gets_its_classes_and_keeps_its_guards(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    db = tmp_path / "scm.db"
    command.upgrade(cfg, "core_0017")
    _seed(db)

    command.upgrade(cfg, "core_0018")
    with sqlite3.connect(db) as c:
        found = dict(c.execute("SELECT id, important FROM audit_log"))
        assert found == {entry_id: row[3] for entry_id, row in ROWS.items()}
        _refused(c, "UPDATE audit_log SET important = 0")
        _refused(c, "DELETE FROM audit_log WHERE id = 'A1'")
        c.execute("INSERT INTO audit_removal (entry_id) VALUES ('A1')")
        c.execute("DELETE FROM audit_log WHERE id = 'A1'")
        _refused(c, "DELETE FROM audit_log WHERE id = 'A2'")

    command.downgrade(cfg, "core_0017")
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT count(*) FROM audit_log").fetchone()[0] == len(ROWS) - 1
        assert "important" not in {r[1] for r in c.execute("PRAGMA table_info(audit_log)")}
        _refused(c, "UPDATE audit_log SET action = 'x'")
        _refused(c, "DELETE FROM audit_log WHERE id = 'A2'")


def test_the_rule_of_the_migration_is_the_rule_of_today(app: FastAPI) -> None:
    """While this is the newest rule. A later change of the rule needs no migration (an
    entry keeps its class); this test is then dropped with a word about it."""
    [path] = (Path(migrate.__file__).parents[2] / "migrations" / "versions").glob(
        "core_*_audit_retention.py"
    )
    spec = importlib.util.spec_from_file_location("core_audit_retention", path)
    assert spec is not None and spec.loader is not None
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    known = entities()
    assert {t for t, e in known.items() if e.important} - NEWER == set(m.TABLES)
    assert {(t, f) for t, e in known.items() for f in e.important_fields} == set(m.FIELDS)
    listed = {a for g in kinds.GROUPS for a in g.actions} | kinds.IMPORTANT_ACTIONS
    actions = {a for a in listed if kinds.is_important("tournament", a)}
    named = {a for a in actions - NEWER_ACTIONS if not a.startswith(tuple(m.ACTION_PREFIXES))}
    assert named == {a for a in m.ACTIONS if not a.startswith(tuple(m.ACTION_PREFIXES))}
