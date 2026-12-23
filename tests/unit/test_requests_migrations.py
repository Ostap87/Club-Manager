"""The migrations behind the requests from the cabinet (absence notices, photos of
certificates and policies, tournaments in the cabinets and the requests to take part),
with rows in the tables: up, down and up again, nothing of the older tables lost,
and no difference from the models."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Engine, create_engine, inspect, text

from app.core import migrate
from app.core.db import Base
from tests.conftest import make_settings

NOW = "2026-12-01 10:00:00"


def _insert(engine: Engine, table: str, **values: object) -> None:
    """A row with something in every column that must have a value."""
    row = dict(values)
    for c in inspect(engine).get_columns(table):
        if c["name"] in row or c["nullable"] or c["default"] is not None:
            continue
        kind = str(c["type"]).upper()
        if "DATETIME" in kind or "TIMESTAMP" in kind:
            row[c["name"]] = NOW
        elif "DATE" in kind:
            row[c["name"]] = "2026-12-01"
        elif "INT" in kind or "BOOL" in kind or "NUMERIC" in kind:
            row[c["name"]] = 0
        else:
            row[c["name"]] = "[]" if "JSON" in kind else "x"
    names = ", ".join(row)
    marks = ", ".join(f":{n}" for n in row)
    with engine.begin() as conn:
        conn.execute(text(f"INSERT INTO {table} ({names}) VALUES ({marks})"), row)  # noqa: S608


def _rows(engine: Engine, sql: str) -> list[tuple[object, ...]]:
    with engine.connect() as conn:
        return [tuple(r) for r in conn.execute(text(sql))]


def test_with_rows_in_the_tables(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    engine = create_engine(settings.db_url)
    command.upgrade(cfg, "heads")
    command.downgrade(cfg, "competitions@competitions_0001")
    _insert(engine, "club", id="club")
    _insert(engine, "athlete", id="athlete", club_id="club")
    _insert(engine, "tournament", id="old", club_id="club", name="Cup")

    # What was entered before the upgrade is not shown to the families by itself.
    command.upgrade(cfg, "heads")
    seen = "SELECT id, name, member_club_id, hidden FROM tournament ORDER BY id"
    assert _rows(engine, seen) == [("old", "Cup", None, 1)]
    _insert(engine, "tournament", id="new", club_id="club", name="Open")
    assert _rows(engine, seen)[0] == ("new", "Open", None, 0)
    _insert(engine, "absence_notice", id="a", club_id="club", athlete_id="athlete")
    _insert(engine, "medical_certificate", id="c", club_id="club", athlete_id="athlete")
    _insert(
        engine,
        "medical_certificate_upload",
        id="u",
        club_id="club",
        athlete_id="athlete",
        certificate_id="c",
    )
    _insert(engine, "insurance_policy", id="p", club_id="club", athlete_id="athlete")
    _insert(
        engine,
        "insurance_policy_upload",
        id="pu",
        club_id="club",
        athlete_id="athlete",
        policy_id="p",
    )
    entry = {"club_id": "club", "athlete_id": "athlete", "tournament_id": "new"}
    _insert(engine, "tournament_registration", id="r", **entry)
    _insert(engine, "tournament_request", id="q", registration_id="r", **entry)

    command.downgrade(cfg, "competitions@competitions_0001")
    command.downgrade(cfg, "insurance@insurance_0001")
    command.downgrade(cfg, "medical@medical_0001")
    command.downgrade(cfg, "absence@base")
    tables = set(inspect(engine).get_table_names())
    assert not tables & {
        "absence_notice",
        "insurance_policy_upload",
        "medical_certificate_upload",
        "tournament_request",
    }
    assert _rows(engine, "SELECT id FROM tournament ORDER BY id") == [("new",), ("old",)]
    assert _rows(engine, "SELECT id FROM medical_certificate") == [("c",)]
    assert _rows(engine, "SELECT id FROM insurance_policy") == [("p",)]
    assert _rows(engine, "SELECT id FROM tournament_registration") == [("r",)]
    assert _rows(engine, "SELECT id FROM athlete") == [("athlete",)]

    command.upgrade(cfg, "heads")
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    engine.dispose()
