"""telegram_hub_0001: fresh upgrade, downgrade of the branch to base, upgrade again, and
no difference between the migration and the models."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect

from app.core import migrate
from app.core.db import Base
from tests.conftest import make_settings

TABLES = {
    "tg_chat",
    "tg_post",
    "tg_conversation",
    "tg_message",
    "tg_broadcast",
    "tg_broadcast_recipient",
    "tg_link_code",
    "tg_template",
    "tg_club_settings",
    "tg_state",
    "tg_request",
}


def test_telegram_migration_round_trip(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    engine = create_engine(settings.db_url)

    def tables() -> set[str]:
        return set(inspect(engine).get_table_names()) & TABLES

    command.upgrade(cfg, "heads")
    assert tables() == TABLES
    command.downgrade(cfg, "telegram_hub@base")
    assert tables() == set()
    command.upgrade(cfg, "heads")
    assert tables() == TABLES
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    engine.dispose()


def test_migration_only_creates() -> None:
    src = (
        Path(__file__).parents[2]
        / "app/modules/telegram_hub/migrations/telegram_hub_0001_initial.py"
    ).read_text(encoding="utf-8")
    upgrade = src.split("def upgrade()", 1)[1].split("def downgrade()", 1)[0]
    for op_name in ("alter_column", "drop_table", "drop_column", "add_column", "recreate"):
        assert op_name not in upgrade
