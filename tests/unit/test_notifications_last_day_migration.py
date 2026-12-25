"""notifications_0007: the column comes and goes, and the messages stay."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from sqlalchemy import create_engine, inspect, text

from app.core import migrate
from tests.conftest import make_settings


def test_the_column_comes_and_goes(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    engine = create_engine(settings.db_url)

    def there() -> bool:
        columns = inspect(engine).get_columns("notification_delivery")
        return "last_day" in {c["name"] for c in columns}

    command.upgrade(cfg, "heads")
    assert there()
    with engine.begin() as con:
        con.execute(
            text(
                "insert into club (id, name, slug, settings, created_at, updated_at)"
                " values ('c1', 'Клуб', 'c1', '{}', '2026-12-01', '2026-12-01')"
            )
        )
        con.execute(
            text(
                "insert into notification_delivery (id, club_id, kind, channel, recipient,"
                " title, body, dedup_key, status, attempts, created_at, updated_at) values"
                " ('d1', 'c1', 'custom', 'email', 'a@example.com', 'x', 'y', 'k', 'queued', 0,"
                " '2026-12-01', '2026-12-01')"
            )
        )
    command.downgrade(cfg, "notifications_0006")
    assert not there()
    command.upgrade(cfg, "heads")
    with engine.connect() as con:
        rows = con.execute(text("select id, last_day from notification_delivery")).all()
        assert rows == [("d1", None)]
    engine.dispose()
