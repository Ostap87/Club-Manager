"""attention_0001, attention_0002: fresh upgrade, downgrade of the attention branch to base, upgrade again, no
difference between the migrations and the models, and no table rebuild."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect

from app.core import migrate
from app.core.db import Base
from tests.conftest import make_settings

TABLES = {"attention_mark", "attention_trouble"}
MIGRATIONS = Path(__file__).resolve().parents[2] / "app" / "modules" / "attention" / "migrations"


def test_attention_migration_round_trip(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    engine = create_engine(settings.db_url)

    def tables() -> set[str]:
        return set(inspect(engine).get_table_names()) & TABLES

    command.upgrade(cfg, "heads")
    assert tables() == TABLES
    command.downgrade(cfg, "attention@base")
    assert tables() == set()
    assert "club" in inspect(engine).get_table_names()
    command.upgrade(cfg, "heads")
    assert tables() == TABLES
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    engine.dispose()


def test_attention_migrations_never_rebuild_tables() -> None:
    for path in MIGRATIONS.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        for forbidden in ("batch_alter_table", "alter_column", "drop_column", "create_foreign_key"):
            assert forbidden not in source, f"{path.name}: {forbidden}"
