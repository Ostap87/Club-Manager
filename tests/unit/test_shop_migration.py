"""shop_0003: the line of sizes becomes rows and back again, nothing is lost."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, text

from app.core import migrate
from app.core.db import Base
from tests.conftest import make_settings

NOW = "2026-12-01 10:00:00"
LINES = {
    "item-s": "S, M ,L,,S",
    "item-one": None,
    "item-blank": " , ",
    "item-gone": "A1, A2",
    "item-long": "x" * 200,
}


def test_sizes_become_rows_and_back(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    engine = create_engine(settings.db_url)
    command.upgrade(cfg, "heads")
    command.downgrade(cfg, "shop@shop_0002")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO club (id, name, slug, settings, created_at, updated_at)"
                " VALUES ('club', 'Клуб', 'club', '{}', :now, :now)"
            ),
            {"now": NOW},
        )
        for item, sizes in LINES.items():
            conn.execute(
                text(
                    "INSERT INTO shop_item (id, club_id, name, category, currency, sizes,"
                    " availability, is_active, sort_order, created_at, updated_at, deleted_at)"
                    " VALUES (:id, 'club', :id, 'other', 'UAH', :sizes, 'in_stock', 1, 0,"
                    " :now, :now, :gone)"
                ),
                {"id": item, "sizes": sizes, "now": NOW, "gone": NOW if "gone" in item else None},
            )
        conn.execute(
            text(
                "INSERT INTO shop_order (id, club_id, item_id, item_name, size, quantity, currency,"
                " status, paid, created_at, updated_at)"
                " VALUES ('order', 'club', 'item-s', 'Річ', 'M', 2, 'UAH', 'ready', 1, :now, :now)"
            ),
            {"now": NOW},
        )

    command.upgrade(cfg, "heads")
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT item_id, name FROM shop_size ORDER BY item_id, position"))
        found: dict[str, list[str]] = {}
        for item, name in rows:
            found.setdefault(item, []).append(name)
        assert found == {
            "item-s": ["S", "M", "L"],
            "item-one": [""],
            "item-blank": [""],
            "item-gone": ["A1", "A2"],
            "item-long": ["x" * 200],
        }
        counted = conn.execute(text("SELECT count_stock, expected_on FROM shop_item")).all()
        assert all(not c and day is None for c, day in counted)  # nobody has to count
        order = conn.execute(
            text(
                "SELECT item_id, size, quantity, status, paid, stock_taken, basket_id, paid_on,"
                " paid_method FROM shop_order"
            )
        ).one()
        # Paid, and nobody makes up when.
        assert tuple(order) == ("item-s", "M", 2, "ready", 1, 0, None, None, None)
        size = "SELECT name, item_id FROM shop_size WHERE id = (SELECT size_id FROM shop_order)"
        assert tuple(conn.execute(text(size)).one()) == ("M", "item-s")
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []

    command.downgrade(cfg, "shop@shop_0002")
    with engine.connect() as conn:
        lines = dict(conn.execute(text("SELECT id, sizes FROM shop_item")).tuples().all())
        assert lines == {
            "item-s": "S, M, L",
            "item-one": None,
            "item-blank": None,
            "item-gone": "A1, A2",
            "item-long": "x" * 200,
        }
        assert conn.execute(text("SELECT item_id FROM shop_order")).scalar() == "item-s"
    command.upgrade(cfg, "heads")
    engine.dispose()
