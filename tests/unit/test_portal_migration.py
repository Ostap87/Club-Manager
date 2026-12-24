"""portal_0002: the index of one own account per athlete goes up and down and matches the
models; a database that holds two own accounts of one athlete already keeps every row and
gets the index once the extra account is closed."""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Connection, Engine, create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from app.core import migrate
from app.core.db import Base
from tests.conftest import make_settings

INDEX = "ux_portal_link_self"
MIGRATIONS = Path(__file__).resolve().parents[2] / "app" / "modules" / "portal" / "migrations"
NOW = "2026-12-24 10:00:00"


def _indexes(engine: Engine) -> set[str | None]:
    return {i["name"] for i in inspect(engine).get_indexes("portal_link")}


def _row(conn: Connection, table: str, **known: object) -> None:
    """A plain row: what is given, and something for every other column that needs a
    value (the tables of other modules change; this test is about the links)."""
    values: dict[str, object] = {}
    for col in inspect(conn).get_columns(table):
        if col["nullable"] or col.get("default") is not None:
            continue
        kind = str(col["type"]).upper()
        if kind == "DATE":
            values[col["name"]] = "2000-01-01"
        elif "DATE" in kind or "TIME" in kind:
            values[col["name"]] = NOW
        elif any(k in kind for k in ("INT", "BOOL", "NUM", "FLOAT")):
            values[col["name"]] = 0
        elif "JSON" in kind:
            values[col["name"]] = "{}"
        else:
            values[col["name"]] = f"{table}-{known['id']}"
    values.update(known)
    names = ", ".join(f'"{n}"' for n in values)
    marks = ", ".join(f":{n}" for n in values)
    conn.execute(text(f'INSERT INTO "{table}" ({names}) VALUES ({marks})'), values)  # noqa: S608


def _seed(engine: Engine) -> None:
    """A club, an athlete and three accounts."""
    with engine.begin() as conn:
        _row(conn, "club", id="C1")
        for n in (1, 2, 3):
            _row(conn, "user", id=f"U{n}")
        _row(conn, "athlete", id="A1", club_id="C1")


def _link(engine: Engine, link_id: str, user_id: str, relation: str = "self") -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO portal_link (id, club_id, user_id, athlete_id, relation, "
                "created_at, updated_at) VALUES (:id, 'C1', :user, 'A1', :relation, :now, :now)"
            ),
            {"id": link_id, "user": user_id, "relation": relation, "now": NOW},
        )


def test_portal_migration_round_trip(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    engine = create_engine(settings.db_url)

    command.upgrade(cfg, "heads")
    assert INDEX in _indexes(engine)
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    _seed(engine)
    _link(engine, "L1", "U1")
    _link(engine, "L2", "U2", "parent")
    _link(engine, "L3", "U3", "parent")
    with pytest.raises(IntegrityError):
        _link(engine, "L4", "U2")

    command.downgrade(cfg, "portal@portal_0001")
    assert INDEX not in _indexes(engine) and "ux_portal_link_live" in _indexes(engine)
    command.upgrade(cfg, "heads")
    assert INDEX in _indexes(engine)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM portal_link")).scalar() == 3
    engine.dispose()


def test_two_own_accounts_made_before_are_kept_and_the_index_waits(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    engine = create_engine(settings.db_url)

    # The database of 1.4.0 with what it allowed: two own accounts of one athlete.
    command.upgrade(cfg, "heads")
    command.downgrade(cfg, "portal@portal_0001")
    _seed(engine)
    _link(engine, "L1", "U1")
    _link(engine, "L2", "U2")

    def rows() -> list[tuple[str, str, object, object]]:
        with engine.connect() as conn:
            found = conn.execute(
                text("SELECT id, relation, ended_at, deleted_at FROM portal_link ORDER BY id")
            )
            return [tuple(r) for r in found]

    before = rows()
    command.upgrade(cfg, "heads")  # does not fail and changes no row
    assert rows() == before and INDEX not in _indexes(engine)
    command.downgrade(cfg, "portal@portal_0001")  # nothing to drop: no error either
    command.upgrade(cfg, "heads")
    assert rows() == before and INDEX not in _indexes(engine)

    # The staff closes the extra account; the two commands of the migration's note make
    # the index.
    with engine.begin() as conn:
        conn.execute(text("UPDATE portal_link SET ended_at = :now WHERE id = 'L2'"), {"now": NOW})
    command.downgrade(cfg, "portal@portal_0001")
    command.upgrade(cfg, "heads")
    assert INDEX in _indexes(engine)
    with pytest.raises(IntegrityError):
        _link(engine, "L3", "U3")
    engine.dispose()


def test_portal_migrations_never_rebuild_tables() -> None:
    for path in MIGRATIONS.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        for forbidden in ("batch_alter_table", "alter_column", "drop_column", "create_foreign_key"):
            assert forbidden not in source, f"{path.name}: {forbidden}"
