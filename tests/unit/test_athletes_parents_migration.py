"""athletes_0009: the parents / guardians block. The emergency contact that is a parent's
becomes the first entry and keeps the coach's mark of athletes_0008 (#127); the downgrade
puts the mark back on the athlete; the migrations match the models."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect

from app.core import migrate
from app.core.db import Base
from tests.conftest import make_settings

NOW = "2026-01-01 00:00:00"
MARKED = "2026-02-01 10:00:00"
# id, birth date, emergency name, relationship, phone, verified at
ROWS = (
    ("A1", "1990-01-01", "Друг Іван", "друг", "+380671110001", MARKED),
    ("A2", "2015-01-01", "Олена", "мама", "+380671110002", None),
    ("A3", "1990-01-01", "Марія", "дружина", "+380671110003", None),
    ("A4", "1990-01-01", "Петро", "тато", "+380671110004", None),
    # Written before the phone was normalised, with a messy name, and confirmed.
    ("A5", "1990-01-01", "  Ірина   Бойко ", "мати", "067 111 0005", MARKED),
    # A minor whose emergency contact has no phone.
    ("A6", "2015-01-01", "Тарас", "батько", None, None),
)


def test_parents_migration_moves_the_mark_and_round_trips(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    db = Path(str(cfg.get_main_option("sqlalchemy.url")).removeprefix("sqlite:///"))
    engine = create_engine(settings.db_url)

    command.upgrade(cfg, "heads")
    command.downgrade(cfg, "athletes_0008")
    assert "athlete_parent" not in inspect(engine).get_table_names()
    with sqlite3.connect(db) as c:
        c.execute(
            "INSERT INTO club (id, name, slug, settings, created_at, updated_at)"
            " VALUES ('C1', 'C1', 'c1', '{}', ?, ?)",
            (NOW, NOW),
        )
        for aid, born, name, rel, phone, marked in ROWS:
            c.execute(
                "INSERT INTO athlete (id, club_id, first_name, last_name, birth_date, status,"
                " consent_given, search_text, sort_name, emergency_name,"
                " emergency_relationship, emergency_phone, emergency_verified_at,"
                " emergency_verified_by, created_at, updated_at)"
                " VALUES (?, 'C1', 'I', 'B', ?, 'active', 0, 'x', 'x', ?, ?, ?, ?, ?, ?, ?)",
                (aid, born, name, rel, phone, marked, "U1" if marked else None, NOW, NOW),
            )

    command.upgrade(cfg, "heads")
    with sqlite3.connect(db) as c:
        parents = {
            row[0]: row[1:]
            for row in c.execute(
                "SELECT athlete_id, position, name, relation, phone, verified_at, verified_by,"
                " club_id FROM athlete_parent WHERE deleted_at IS NULL"
            )
        }
    # A confirmed contact, a minor's and a parent-like relationship move; a wife does not.
    assert set(parents) == {"A1", "A2", "A4", "A5", "A6"}
    assert parents["A1"][:4] == (0, "Друг Іван", "other", "+380671110001")
    assert parents["A1"][4] and parents["A1"][5:] == ("U1", "C1")
    assert parents["A2"][2] == "mother" and parents["A2"][4] is None
    assert parents["A4"][2] == "father"
    assert parents["A5"][1:4] == ("Ірина Бойко", "mother", "+380671110005")
    assert parents["A5"][4] is not None
    assert parents["A6"][1:4] == ("Тарас", "father", None)
    columns = {c["name"] for c in inspect(engine).get_columns("athlete")}
    assert "emergency_verified_at" not in columns and "emergency_name" in columns

    command.downgrade(cfg, "athletes_0008")
    with sqlite3.connect(db) as c:
        marks = dict(
            c.execute("SELECT id, emergency_verified_by FROM athlete ORDER BY id").fetchall()
        )
    assert marks == {"A1": "U1", "A2": None, "A3": None, "A4": None, "A5": "U1", "A6": None}

    command.upgrade(cfg, "heads")
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    engine.dispose()
