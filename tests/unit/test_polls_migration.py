"""polls_0001: fresh upgrade, downgrade of the branch to base, upgrade again, no
difference between the migrations and the models, and valid SQL on PostgreSQL."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from app.core import migrate
from app.core.db import Base
from tests.conftest import make_settings

TABLES = {"poll", "poll_answer", "poll_message", "poll_recipient", "poll_tally"}


def test_polls_migration_round_trip(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    engine = create_engine(settings.db_url)

    def tables() -> set[str]:
        return set(inspect(engine).get_table_names()) & TABLES

    command.upgrade(cfg, "heads")
    assert tables() == TABLES
    command.downgrade(cfg, "polls@base")
    assert tables() == set()
    command.upgrade(cfg, "heads")
    assert tables() == TABLES
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    engine.dispose()


def test_the_tables_compile_for_postgresql() -> None:
    import app.modules.polls.models  # noqa: F401

    for name in sorted(TABLES):
        table = Base.metadata.tables[name]
        ddl = str(CreateTable(table).compile(dialect=postgresql.dialect()))
        assert "DATETIME" not in ddl and f"CREATE TABLE {name}" in ddl
        for index in table.indexes:
            assert str(CreateIndex(index).compile(dialect=postgresql.dialect()))
