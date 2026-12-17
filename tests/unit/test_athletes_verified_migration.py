"""athletes_0008: the emergency-contact verification columns go away on downgrade, come
back on upgrade, and the migrations match the models."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect

from app.core import migrate
from app.core.db import Base
from tests.conftest import make_settings

COLUMNS = {"emergency_verified_at", "emergency_verified_by"}


def test_emergency_verified_migration_round_trip(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    engine = create_engine(settings.db_url)

    def columns() -> set[str]:
        return {c["name"] for c in inspect(engine).get_columns("athlete")} & COLUMNS

    command.upgrade(cfg, "heads")
    assert columns() == COLUMNS
    command.downgrade(cfg, "athletes_0007")
    assert columns() == set()
    command.upgrade(cfg, "heads")
    assert columns() == COLUMNS
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    engine.dispose()
