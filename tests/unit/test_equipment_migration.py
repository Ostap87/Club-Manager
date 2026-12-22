"""equipment_0001: up, down to the base of the branch, up again, no difference from the
models; and the rule "one thing, one open issue" as PostgreSQL gets it."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Index, Table, create_engine, inspect
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex

from app.core import migrate
from app.core.db import Base
from app.modules.equipment.models import EquipmentIssue, EquipmentItem
from tests.conftest import make_settings

TABLES = {"equipment_item", "equipment_issue"}


def test_equipment_migration_round_trip(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    engine = create_engine(settings.db_url)

    def tables() -> set[str]:
        return set(inspect(engine).get_table_names()) & TABLES

    command.upgrade(cfg, "heads")
    assert tables() == TABLES
    command.downgrade(cfg, "equipment@base")
    assert tables() == set()
    command.upgrade(cfg, "heads")
    assert tables() == TABLES
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    engine.dispose()


def _postgres(table: object, name: str) -> str:
    assert isinstance(table, Table)
    index: Index = next(i for i in table.indexes if i.name == name)
    return " ".join(str(CreateIndex(index).compile(dialect=postgresql.dialect())).split())  # type: ignore[no-untyped-call]


def test_the_unique_rules_are_partial_on_postgresql_too() -> None:
    open_issue = _postgres(EquipmentIssue.__table__, "uq_equipment_issue_open")
    assert open_issue.startswith("CREATE UNIQUE INDEX")
    assert open_issue.endswith("(item_id) WHERE deleted_at IS NULL AND returned_on IS NULL")
    number = _postgres(EquipmentItem.__table__, "uq_equipment_item_club_number")
    assert number.startswith("CREATE UNIQUE INDEX") and "WHERE deleted_at IS NULL" in number
