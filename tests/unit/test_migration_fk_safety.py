"""Upgrading an SQLite database with data must not lose rows through FK cascades.

athletes_0002 rebuilds the ``athlete`` table (batch ``create_foreign_key``). With foreign
keys on, dropping the old table cascades to every ``ON DELETE CASCADE`` child. Migrations
therefore run with foreign keys off and verify integrity with ``foreign_key_check``.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from alembic import command

from app.core import migrate
from tests.conftest import make_settings

NOW = "2026-01-01 00:00:00"


def _cfg(tmp_path: Path):  # type: ignore[no-untyped-def]
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    db = Path(str(cfg.get_main_option("sqlalchemy.url")).removeprefix("sqlite:///"))
    return cfg, db


def _seed(db: Path) -> None:
    with sqlite3.connect(db) as c:
        c.execute(
            "INSERT INTO club (id, name, slug, settings, created_at, updated_at)"
            " VALUES ('C1', 'Club', 'club', '{}', ?, ?)",
            (NOW, NOW),
        )
        c.execute(
            "INSERT INTO athlete (id, club_id, first_name, last_name, birth_date, status,"
            " consent_given, search_text, sort_name, created_at, updated_at)"
            " VALUES ('A1', 'C1', 'Ivan', 'Bilyk', '2000-01-01', 'active', 0, 'x', 'x', ?, ?)",
            (NOW, NOW),
        )
        c.execute(
            "INSERT INTO discipline (id, club_id, name, color, sort_order, is_active,"
            " created_at, updated_at) VALUES ('D1', 'C1', 'BJJ', 'blue', 0, 1, ?, ?)",
            (NOW, NOW),
        )
        c.execute("INSERT INTO athlete_discipline (athlete_id, discipline_id) VALUES ('A1', 'D1')")
        c.execute(
            "INSERT INTO athlete_weight (id, club_id, athlete_id, measured_on, weight_kg,"
            " created_at, updated_at) VALUES ('W1', 'C1', 'A1', '2026-01-01', 70.5, ?, ?)",
            (NOW, NOW),
        )


def _children(db: Path) -> tuple[int, int, int]:
    with sqlite3.connect(db) as c:
        return (
            c.execute("SELECT count(*) FROM athlete").fetchone()[0],
            c.execute("SELECT count(*) FROM athlete_discipline").fetchone()[0],
            c.execute("SELECT count(*) FROM athlete_weight").fetchone()[0],
        )


def test_upgrade_with_data_keeps_athlete_children(tmp_path: Path) -> None:
    cfg, db = _cfg(tmp_path)
    command.upgrade(cfg, "athletes_0001")
    _seed(db)

    command.upgrade(cfg, "heads")

    assert _children(db) == (1, 1, 1)
    with sqlite3.connect(db) as c:
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []


def test_upgrade_fails_on_broken_references(tmp_path: Path) -> None:
    cfg, db = _cfg(tmp_path)
    command.upgrade(cfg, "athletes_0001")
    with sqlite3.connect(db) as c:
        c.execute("PRAGMA foreign_keys=OFF")
        c.execute(
            "INSERT INTO athlete_weight (id, club_id, athlete_id, measured_on, weight_kg,"
            " created_at, updated_at) VALUES ('W1', 'NOPE', 'NOPE', '2026-01-01', 1, ?, ?)",
            (NOW, NOW),
        )

    with pytest.raises(RuntimeError, match="athlete_weight"):
        command.upgrade(cfg, "heads")
