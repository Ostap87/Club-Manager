"""notifications_0008: a rule of the version before has no first day, on or off."""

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
        columns = inspect(engine).get_columns("reminder_rule")
        return "effective_from" in {c["name"] for c in columns}

    command.upgrade(cfg, "heads")
    command.downgrade(cfg, "notifications_0007")
    assert not there()
    with engine.begin() as con:
        con.execute(
            text(
                "insert into club (id, name, slug, settings, created_at, updated_at)"
                " values ('c1', 'Клуб', 'c1', '{}', '2026-12-01', '2026-12-01')"
            )
        )
        for rule_id, enabled in (("r1", 1), ("r2", 0)):
            con.execute(
                text(
                    "insert into reminder_rule (id, club_id, name, kind, days_before, send_time,"
                    " enabled, destination_ids, user_ids, emails, to_cabinets, created_at,"
                    " updated_at) values (:id, 'c1', 'Борг', 'membership_debt', 3, '09:00', :on,"
                    " '[]', '[]', '[]', 0, '2026-12-01', '2026-12-01')"
                ),
                {"id": rule_id, "on": enabled},
            )
    stored = text("select id, name, enabled, updated_at from reminder_rule order by id")
    with engine.connect() as con:
        before = con.execute(stored).all()
    command.upgrade(cfg, "heads")
    assert there()
    with engine.connect() as con:
        assert con.execute(stored).all() == before
        rows = con.execute(text("select effective_from from reminder_rule")).all()
        assert rows == [(None,), (None,)]
    command.downgrade(cfg, "notifications_0007")
    with engine.connect() as con:
        assert con.execute(stored).all() == before
    engine.dispose()
