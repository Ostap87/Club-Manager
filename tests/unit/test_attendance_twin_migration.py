"""attendance_0005: one live sheet per training of a group. A database that already has
two sheets of one training keeps both (nothing is deleted or merged): all but one are
marked ``twin`` and stay outside the index, which is there for every other training."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine

from app.core import migrate
from app.core.db import Base
from tests.conftest import make_settings

NOW = "2026-01-01 00:00:00"
INDEXES = {"uq_attendance_session_training", "uq_attendance_session_training_no_hour"}
GROUP = "group:G1"


def _cfg(tmp_path: Path) -> tuple[Config, Path]:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    return cfg, Path(str(cfg.get_main_option("sqlalchemy.url")).removeprefix("sqlite:///"))


def _sheet(
    c: sqlite3.Connection,
    sid: str,
    *,
    hour: str | None = "18:00:00.000000",
    day: str = "2026-03-02",
    source: str | None = GROUP,
    deleted: bool = False,
    note: str | None = None,
    marks: int = 0,
) -> None:
    c.execute(
        "INSERT INTO attendance_session (id, club_id, member_club_id, held_on, start_time,"
        " source, note, deleted_at, created_at, updated_at)"
        " VALUES (?, 'C1', 'M1', ?, ?, ?, ?, ?, ?, ?)",
        (sid, day, hour, source, note, NOW if deleted else None, NOW, NOW),
    )
    for n in range(marks):
        c.execute(
            "INSERT INTO attendance_mark (id, club_id, session_id, athlete_id, status,"
            " created_at, updated_at) VALUES (?, 'C1', ?, ?, 'present', ?, ?)",
            (f"{sid}-{n}", sid, f"A{n}", NOW, NOW),
        )


def _seed(db: Path) -> None:
    with sqlite3.connect(db) as c:
        c.execute(
            "INSERT INTO club (id, name, slug, settings, created_at, updated_at)"
            " VALUES ('C1', 'Club', 'club', '{}', ?, ?)",
            (NOW, NOW),
        )
        c.execute(
            "INSERT INTO member_club (id, club_id, name, color, sort_order, is_active,"
            " created_at, updated_at) VALUES ('M1', 'C1', 'Hall', 'blue', 0, 1, ?, ?)",
            (NOW, NOW),
        )
        for n in range(2):
            c.execute(
                "INSERT INTO athlete (id, club_id, first_name, last_name, birth_date, status,"
                " consent_given, search_text, sort_name, created_at, updated_at)"
                " VALUES (?, 'C1', 'Ivan', 'Bilyk', '2000-01-01', 'active', 0, 'x', 'x', ?, ?)",
                (f"A{n}", NOW, NOW),
            )
        # Two sheets of one training, both with marks: the older one stays the sheet.
        _sheet(c, "S01", marks=1)
        _sheet(c, "S02", marks=2)
        # An empty one made first and the one that says something: that one stays.
        _sheet(c, "S03", day="2026-03-04")
        _sheet(c, "S04", day="2026-03-04", note="Cold hall")
        # Three without an hour.
        _sheet(c, "S05", hour=None, marks=1)
        _sheet(c, "S06", hour=None, marks=1)
        _sheet(c, "S07", hour=None)
        # Not the same training: another hour, a deleted sheet, the lists of the club.
        _sheet(c, "S08", hour="19:00:00.000000", marks=1)
        _sheet(c, "S09", day="2026-03-09", marks=1)
        _sheet(c, "S10", day="2026-03-09", marks=1, deleted=True)
        _sheet(c, "S11", source=None, hour=None, marks=1)
        _sheet(c, "S12", source=None, hour=None, marks=1)


def _twins(db: Path) -> set[str]:
    with sqlite3.connect(db) as c:
        return {r[0] for r in c.execute("SELECT id FROM attendance_session WHERE twin")}


def _indexes(db: Path) -> set[str]:
    with sqlite3.connect(db) as c:
        rows = c.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
        return {r[0] for r in rows} & INDEXES


def _counts(db: Path) -> tuple[int, int]:
    with sqlite3.connect(db) as c:
        return (
            c.execute("SELECT count(*) FROM attendance_session").fetchone()[0],
            c.execute("SELECT count(*) FROM attendance_mark").fetchone()[0],
        )


def test_sheets_doubled_already_are_kept_and_marked(tmp_path: Path) -> None:
    cfg, db = _cfg(tmp_path)
    command.upgrade(cfg, "heads")
    command.downgrade(cfg, "attendance@attendance_0004")
    assert _indexes(db) == set()
    _seed(db)
    before = _counts(db)

    command.upgrade(cfg, "heads")
    assert _counts(db) == before
    assert _indexes(db) == INDEXES
    assert _twins(db) == {"S02", "S03", "S06", "S07"}
    with sqlite3.connect(db) as c:
        # The trainings that had one sheet, and those that had two, take no new one.
        for sid, hour, day in (
            ("N1", "19:00:00.000000", "2026-03-02"),
            ("N2", "18:00:00.000000", "2026-03-02"),
            ("N3", None, "2026-03-02"),
            ("N4", "18:00:00.000000", "2026-03-09"),
        ):
            with pytest.raises(sqlite3.IntegrityError):
                _sheet(c, sid, hour=hour, day=day)
        _sheet(c, "N5", day="2026-03-16")
        _sheet(c, "N6", source=None, hour=None)
    engine = create_engine(f"sqlite:///{db.as_posix()}")
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    engine.dispose()

    command.downgrade(cfg, "attendance@attendance_0004")
    assert _indexes(db) == set()
    with sqlite3.connect(db) as c:
        columns = {r[1] for r in c.execute("PRAGMA table_info(attendance_session)")}
        assert "twin" not in columns
        _sheet(c, "N7", day="2026-03-16")  # as before the rule
    assert _counts(db) == (before[0] + 3, before[1])
    command.upgrade(cfg, "heads")
    assert _twins(db) == {"S02", "S03", "S06", "S07", "N7"}


def test_a_database_without_doubles_gets_the_index_and_no_marks(tmp_path: Path) -> None:
    cfg, db = _cfg(tmp_path)
    command.upgrade(cfg, "heads")
    assert _indexes(db) == INDEXES and _twins(db) == set()
