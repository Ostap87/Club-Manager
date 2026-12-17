"""athletes_0007: the built-in grappling gets a general row and two variants (S2.AD,
criteria 20-22): untouched defaults, a renamed, switched-off or re-dressed row, a club
without rows, names that would repeat, an own row adopted, a second run, and the downgrade."""

from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

from alembic import command
from sqlalchemy import create_engine

from app.core import migrate
from app.modules.athletes.disciplines import name_lookup
from app.modules.athletes.domain import fold
from tests.conftest import make_settings

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "app/modules/athletes/migrations/athletes_0007_discipline_variants.py"
NOW = "2026-01-01 00:00:00"
OLD = (
    ("mma", "MMA", None, "red", 10),
    ("grappling", "Grappling (No-Gi)", "nogi", "orange", 20),
    ("bjj_gi", "BJJ Gi", "gi", "blue", 30),
    ("bjj_nogi", "BJJ No-Gi", "nogi", "violet", 40),
    ("pankration", "Pankration", None, "amber", 50),
)
SEVEN = ["MMA", "Греплінг", "Греплінг Gi", "Греплінг No-Gi", "BJJ Gi", "BJJ No-Gi", "Панкратіон"]


def _cfg(tmp_path: Path) -> tuple[Any, Path]:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    db = Path(str(cfg.get_main_option("sqlalchemy.url")).removeprefix("sqlite:///"))
    return cfg, db


def _club(c: sqlite3.Connection, club: str, **grappling: Any) -> None:
    """A club with the five old defaults; ``grappling`` overrides columns of that row."""
    c.execute(
        "INSERT INTO club (id, name, slug, settings, created_at, updated_at)"
        " VALUES (?, ?, ?, '{}', ?, ?)",
        (club, club, club.lower(), NOW, NOW),
    )
    for code, name, attire, color, order in OLD:
        row = {
            "name": name,
            "attire": attire,
            "color": color,
            "sort_order": order,
            "is_active": 1,
            "deleted_at": None,
        }
        if code == "grappling":
            row |= grappling
        c.execute(
            "INSERT INTO discipline (id, club_id, code, name, attire, color, sort_order,"
            " is_active, deleted_at, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (f"{club}-{code}", club, code, *row.values(), NOW, NOW),
        )


def _seed(db: Path) -> None:
    with sqlite3.connect(db) as c:
        _club(c, "UNTOUCHED")
        _club(c, "RENAMED", name="Грепл", color="pink", sort_order=5)
        _club(c, "OFF", is_active=0)
        _club(c, "GONE", deleted_at=NOW)
        _club(c, "DRESSED", attire="gi")
        # The club named its No-Gi row like the new general one.
        _club(c, "CLASH", name="Греплінг")
        # The admin already made «Греплінг Gi» of the club's own (no code).
        _club(c, "OWNGI")
        c.execute(
            "INSERT INTO discipline (id, club_id, code, name, attire, color, sort_order,"
            " is_active, created_at, updated_at)"
            " VALUES ('OWNGI-own', 'OWNGI', NULL, ' греплінг  GI ', 'gi', 'slate', 60, 1, ?, ?)",
            (NOW, NOW),
        )
        c.execute(
            "INSERT INTO club (id, name, slug, settings, created_at, updated_at)"
            " VALUES ('EMPTY', 'Empty', 'empty', '{}', ?, ?)",
            (NOW, NOW),
        )
        c.execute(
            "INSERT INTO athlete (id, club_id, first_name, last_name, birth_date, status,"
            " consent_given, search_text, sort_name, created_at, updated_at) VALUES"
            " ('ATHLETE', 'UNTOUCHED', 'Ivan', 'Bilyk', '2000-01-01', 'active', 0, 'x', 'x', ?, ?)",
            (NOW, NOW),
        )
        c.execute(
            "INSERT INTO athlete_discipline (athlete_id, discipline_id)"
            " VALUES ('ATHLETE', 'UNTOUCHED-grappling')"
        )


def _rows(db: Path, club: str) -> dict[str, dict[str, Any]]:
    """The club's disciplines by code, ordered as the reference page lists them."""
    with sqlite3.connect(db) as c:
        c.row_factory = sqlite3.Row
        rows = c.execute(
            "SELECT * FROM discipline WHERE club_id = ? ORDER BY sort_order, name",
            (club,),
        ).fetchall()
    return {str(r["code"]): dict(r) for r in rows}


def _all(db: Path) -> list[tuple[Any, ...]]:
    with sqlite3.connect(db) as c:
        return c.execute("SELECT * FROM discipline ORDER BY id").fetchall()


def _upgraded(tmp_path: Path) -> tuple[Any, Path]:
    cfg, db = _cfg(tmp_path)
    command.upgrade(cfg, "athletes_0006")
    _seed(db)
    command.upgrade(cfg, "heads")
    return cfg, db


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("athletes_0007", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_untouched_defaults_become_the_seven(tmp_path: Path) -> None:
    _, db = _upgraded(tmp_path)
    rows = _rows(db, "UNTOUCHED")
    assert [r["name"] for r in rows.values()] == SEVEN
    general, gi, nogi = rows["grappling"], rows["grappling_gi"], rows["grappling_nogi"]
    # The old row is the No-Gi variant: same id, so the athlete (and every other
    # reference) still points to it.
    assert nogi["id"] == "UNTOUCHED-grappling"
    assert (nogi["attire"], nogi["color"], nogi["sort_order"]) == ("nogi", "orange", 24)
    assert (general["attire"], general["color"], general["sort_order"]) == (None, "emerald", 20)
    assert (gi["attire"], gi["color"], gi["sort_order"]) == ("gi", "teal", 22)
    assert gi["parent_id"] == nogi["parent_id"] == general["id"]
    assert general["parent_id"] is None
    assert all(r["is_active"] == 1 and r["deleted_at"] is None for r in rows.values())
    with sqlite3.connect(db) as c:
        links = c.execute("SELECT discipline_id FROM athlete_discipline").fetchall()
        assert links == [("UNTOUCHED-grappling",)]
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []


def test_what_the_club_edited_is_kept(tmp_path: Path) -> None:
    _, db = _upgraded(tmp_path)

    renamed = _rows(db, "RENAMED")["grappling_nogi"]
    assert (renamed["name"], renamed["color"], renamed["sort_order"]) == ("Грепл", "pink", 5)

    # Switched off or deleted: the new rows come switched off; the old row is untouched.
    for club in ("OFF", "GONE"):
        rows = _rows(db, club)
        assert rows["grappling"]["is_active"] == 0 and rows["grappling_gi"]["is_active"] == 0
        assert rows["grappling"]["deleted_at"] is None
    assert _rows(db, "OFF")["grappling_nogi"]["is_active"] == 0
    assert _rows(db, "GONE")["grappling_nogi"]["deleted_at"] is not None

    # Another attire: the row stays the general discipline and gets both variants.
    rows = _rows(db, "DRESSED")
    general = rows["grappling"]
    assert general["id"] == "DRESSED-grappling"
    assert (general["name"], general["attire"]) == ("Grappling (No-Gi)", "gi")
    assert rows["grappling_gi"]["parent_id"] == rows["grappling_nogi"]["parent_id"] == general["id"]
    assert rows["grappling_gi"]["is_active"] == rows["grappling_nogi"]["is_active"] == 1
    assert rows["grappling_nogi"]["name"] == "Греплінг No-Gi"

    # No rows yet: nothing is made (the service creates the seven on first use).
    assert _rows(db, "EMPTY") == {}


def test_running_the_update_twice_changes_nothing(tmp_path: Path) -> None:
    cfg, db = _upgraded(tmp_path)
    before = _all(db)
    engine = create_engine(str(cfg.get_main_option("sqlalchemy.url")))
    with engine.begin() as conn:
        _module().add_variants(conn)
    engine.dispose()
    assert _all(db) == before


def test_names_never_repeat_and_own_rows_are_adopted(tmp_path: Path) -> None:
    _, db = _upgraded(tmp_path)
    for club in ("CLASH", "OWNGI"):
        with sqlite3.connect(db) as c:
            c.row_factory = sqlite3.Row
            live = c.execute(
                "SELECT id, code, name FROM discipline WHERE club_id = ? AND deleted_at IS NULL"
                " ORDER BY sort_order, name",
                (club,),
            ).fetchall()
        names = [" ".join(r["name"].split()).casefold() for r in live]
        assert len(names) == len(set(names)), club

    clash = _rows(db, "CLASH")
    nogi, general = clash["grappling_nogi"], clash["grappling"]
    assert nogi["id"] == "CLASH-grappling" and nogi["name"] == "Греплінг No-Gi"
    assert general["name"] == "Греплінг" and nogi["parent_id"] == general["id"]
    with sqlite3.connect(db) as c:
        c.row_factory = sqlite3.Row
        live = c.execute(
            "SELECT id, code, name FROM discipline WHERE club_id = 'CLASH' ORDER BY sort_order"
        ).fetchall()
    lookup = name_lookup([SimpleNamespace(**dict(r)) for r in live], fold)
    assert lookup[fold("Греплінг")] == general["id"]
    assert lookup[fold("Grappling (No-Gi)")] == nogi["id"]
    assert lookup[fold("Греплінг No-Gi")] == nogi["id"]

    owngi = _rows(db, "OWNGI")
    gi = owngi["grappling_gi"]
    assert gi["id"] == "OWNGI-own" and "None" not in owngi
    assert (gi["name"], gi["color"]) == (" греплінг  GI ", "slate")
    assert gi["parent_id"] == owngi["grappling"]["id"]


def test_downgrade_restores_the_old_rows(tmp_path: Path) -> None:
    cfg, db = _upgraded(tmp_path)
    # An athlete marked with a row the upgrade added keeps it, as the club's own.
    general = _rows(db, "UNTOUCHED")["grappling"]["id"]
    with sqlite3.connect(db) as c:
        c.execute(
            "INSERT INTO athlete_discipline (athlete_id, discipline_id) VALUES ('ATHLETE', ?)",
            (general,),
        )

    command.downgrade(cfg, "athletes@athletes_0006")

    rows = _rows(db, "UNTOUCHED")
    assert rows["grappling"]["id"] == "UNTOUCHED-grappling"
    assert (rows["grappling"]["name"], rows["grappling"]["sort_order"]) == (
        "Grappling (No-Gi)",
        20,
    )
    assert rows["pankration"]["name"] == "Pankration"
    assert "grappling_gi" not in rows and "grappling_nogi" not in rows
    assert rows["None"]["id"] == general and rows["None"]["name"] == "Греплінг"
    dressed = _rows(db, "DRESSED")
    assert set(dressed) == {code for code, *_ in OLD}
    assert dressed["grappling"]["id"] == "DRESSED-grappling"
    assert _rows(db, "RENAMED")["grappling"]["name"] == "Грепл"
    # The adopted row was the club's own before: it stays, without a code again.
    owngi = _rows(db, "OWNGI")
    assert owngi["None"]["id"] == "OWNGI-own" and "grappling_gi" not in owngi
    with sqlite3.connect(db) as c:
        columns = {row[1] for row in c.execute('PRAGMA table_info("discipline")')}
        assert "parent_id" not in columns
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []

    command.upgrade(cfg, "heads")
    assert [r["name"] for r in _rows(db, "DRESSED").values()] == [
        "MMA",
        "Grappling (No-Gi)",
        "Греплінг Gi",
        "Греплінг No-Gi",
        "BJJ Gi",
        "BJJ No-Gi",
        "Панкратіон",
    ]
