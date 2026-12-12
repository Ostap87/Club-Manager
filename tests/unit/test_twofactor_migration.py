"""core_0003 on an existing SQLite database must not lose rows that reference users.

A batch ("move and copy") rebuild of the ``user`` table drops the old table, and with
foreign keys on the DROP cascades to every ``ON DELETE CASCADE`` child: club memberships,
sessions, grants... After such an upgrade nobody can sign in.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from alembic import command

from app.core import migrate
from tests.conftest import make_settings

NOW = "2026-01-01 00:00:00"


def _seed(db: Path) -> None:
    with sqlite3.connect(db) as c:
        c.execute(
            "INSERT INTO club (id, name, slug, settings, created_at, updated_at)"
            " VALUES ('C1', 'Club', 'club', '{}', ?, ?)",
            (NOW, NOW),
        )
        c.execute(
            'INSERT INTO "user" (id, username, display_name, password_hash, is_active,'
            " is_superadmin, must_change_password, totp_secret, totp_enabled,"
            " created_at, updated_at)"
            " VALUES ('U1', 'boss', 'Boss', 'x', 1, 1, 0, NULL, 0, ?, ?)",
            (NOW, NOW),
        )
        c.execute("INSERT INTO user_club (user_id, club_id, role) VALUES ('U1', 'C1', 'admin')")
        c.execute(
            "INSERT INTO user_session (id, user_id, club_id, csrf_token, created_at,"
            " expires_at, last_seen_at, pending_2fa)"
            " VALUES ('S1', 'U1', 'C1', 't', ?, ?, ?, 0)",
            (NOW, "2099-01-01 00:00:00", NOW),
        )


def _counts(db: Path) -> tuple[int, int, int]:
    with sqlite3.connect(db) as c:
        return (
            c.execute('SELECT count(*) FROM "user"').fetchone()[0],
            c.execute("SELECT count(*) FROM user_club").fetchone()[0],
            c.execute("SELECT count(*) FROM user_session").fetchone()[0],
        )


def test_core_0003_keeps_memberships_and_sessions(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    db = tmp_path / "garda.db"

    command.upgrade(cfg, "core_0002")
    _seed(db)

    command.upgrade(cfg, "heads")
    assert _counts(db) == (1, 1, 1)
    with sqlite3.connect(db) as c:
        cols = {r[1] for r in c.execute('PRAGMA table_info("user")')}
    assert "totp_last_step" in cols

    command.downgrade(cfg, "core_0002")
    assert _counts(db) == (1, 1, 1)
    with sqlite3.connect(db) as c:
        cols = {r[1] for r in c.execute('PRAGMA table_info("user")')}
    assert "totp_last_step" not in cols
