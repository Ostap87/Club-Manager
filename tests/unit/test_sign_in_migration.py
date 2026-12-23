"""core_0019 on a database with people signed in: nobody is signed out, nothing is lost,
the days to set two-step sign-in up begin with the upgrade, and the way back works."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from alembic import command

from app.core import migrate
from app.core.db import utcnow
from tests.conftest import make_settings
from tests.unit.test_twofactor_migration import _counts, _seed


def test_core_0019_up_and_down_keeps_people_and_sessions(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    db = tmp_path / "scm.db"
    command.upgrade(cfg, "core_0002")
    _seed(db)
    command.upgrade(cfg, "core_0017")
    assert _counts(db) == (1, 1, 1)

    command.upgrade(cfg, "heads")

    assert _counts(db) == (1, 1, 1)
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT confirmed_at, device_id FROM user_session").fetchall() == [
            (None, None)
        ]
        marks = c.execute("SELECT key, at FROM installation_mark").fetchall()
        assert [k for k, _at in marks] == ["second_step"]
        at = datetime.fromisoformat(marks[0][1]).replace(tzinfo=UTC)
        assert abs(utcnow() - at) < timedelta(minutes=5)
        assert c.execute("SELECT failed_confirms FROM user_session").fetchall() == [(0,)]
        assert c.execute("SELECT totp_next_secret FROM user").fetchall() == [(None,)]
        c.execute(
            "INSERT INTO sign_in_change (id, user_id, kind, created_at)"
            " VALUES ('C1', 'U1', 'email', '2026-01-01 00:00:00')"
        )
        c.execute(
            "INSERT INTO known_device (id, user_id, token_hash, kind, created_at,"
            " last_seen_at, sign_ins) VALUES ('D1', 'U1', 'h', 'Firefox', ?, ?, 1)",
            ("2026-01-01 00:00:00", "2026-01-01 00:00:00"),
        )

    command.downgrade(cfg, "core@core_0017")

    assert _counts(db) == (1, 1, 1)
    with sqlite3.connect(db) as c:
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        columns = {r[1] for r in c.execute("PRAGMA table_info(user_session)")}
        people = {r[1] for r in c.execute("PRAGMA table_info(user)")}
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    assert not {"known_device", "installation_mark", "sign_in_change"} & tables
    assert not {"confirmed_at", "device_id", "failed_confirms", "failed_confirm_at"} & columns
    assert "totp_next_secret" not in people
    command.upgrade(cfg, "heads")
    assert _counts(db) == (1, 1, 1)
