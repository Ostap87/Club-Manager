"""core_0025 on a database with devices and counted sign-in tries: nothing is lost, the new
columns start empty, and the way back works."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from alembic import command

from app.core import migrate
from tests.conftest import make_settings
from tests.unit.test_twofactor_migration import _counts, _seed

AT = "2026-12-01 00:00:00"


def _columns(db: Path, table: str) -> set[str]:
    with sqlite3.connect(db) as c:
        return {r[1] for r in c.execute(f"PRAGMA table_info({table})")}


def test_core_0025_up_and_down_keeps_devices_and_tries(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    db = tmp_path / "scm.db"
    command.upgrade(cfg, "core_0002")
    _seed(db)
    command.upgrade(cfg, "core_0024")
    with sqlite3.connect(db) as c:
        c.execute(
            "INSERT INTO known_device (id, user_id, token_hash, kind, created_at,"
            " last_seen_at, sign_ins, noticed_at, alarm_hash, alarm_expires_at)"
            " VALUES ('D1', 'U1', 'h', 'Firefox', ?, ?, 3, ?, 'a', ?)",
            (AT, AT, AT, AT),
        )
        c.execute(
            "INSERT INTO login_attempt (id, username, ip, success, created_at)"
            " VALUES ('A1', 'boss', '192.0.2.1', 0, ?)",
            (AT,),
        )

    command.upgrade(cfg, "heads")

    assert _counts(db) == (1, 1, 1)
    with sqlite3.connect(db) as c:
        device = "SELECT id, sign_ins, alarm_hash, refused_at FROM known_device"
        assert c.execute(device).fetchall() == [("D1", 3, "a", None)]
        tried = "SELECT id, username, success, device_id FROM login_attempt"
        assert c.execute(tried).fetchall() == [("A1", "boss", 0, None)]
        c.execute("UPDATE known_device SET refused_at = ?", (AT,))
        c.execute("UPDATE login_attempt SET device_id = 'D1'")
        # core_0026: the devices from before count, and the table of the links is there.
        assert c.execute("SELECT counted FROM known_device").fetchall() == [(1,)]
        c.execute(
            "INSERT INTO device_pass (id, user_id, browser_hash, kind, created_at)"
            " VALUES ('P1', 'U1', 'b', 'Firefox', ?)",
            (AT,),
        )

    command.downgrade(cfg, "core@core_0024")

    assert "refused_at" not in _columns(db, "known_device")
    assert "counted" not in _columns(db, "known_device")
    assert "device_id" not in _columns(db, "login_attempt")
    assert _columns(db, "device_pass") == set()
    assert _counts(db) == (1, 1, 1)
    with sqlite3.connect(db) as c:
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        assert c.execute("SELECT id, sign_ins FROM known_device").fetchall() == [("D1", 3)]
        assert c.execute("SELECT id, username FROM login_attempt").fetchall() == [("A1", "boss")]
        indexes = {r[1] for r in c.execute("PRAGMA index_list(login_attempt)")}
        assert {"ix_login_attempt_username_created", "ix_login_attempt_ip_created"} <= indexes
    command.upgrade(cfg, "heads")
    assert {"refused_at", "counted"} <= _columns(db, "known_device")
    assert "device_id" in _columns(db, "login_attempt")
    assert "link_hash" in _columns(db, "device_pass")
