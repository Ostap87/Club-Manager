"""sport_0002: rank scales of a federation, discipline and weight category of a membership.
Round trip and the rank scales filled in for the built-in federations."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text

from app.core import migrate
from app.core.db import Base
from tests.conftest import make_settings

NEW = {"discipline_id", "weight_category_id"}


def test_sport_0002_round_trip_fills_rank_scales(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    engine = create_engine(settings.db_url)

    def columns(table: str) -> set[str]:
        return {c["name"] for c in inspect(engine).get_columns(table)}

    command.upgrade(cfg, "heads")
    command.downgrade(cfg, "sport_0001")
    assert "rank_scales" not in columns("federation")
    assert not NEW & columns("federation_membership")

    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO club (id, name, slug, settings, created_at, updated_at)"
                " VALUES ('club', 'Club', 'club', '{}', :now, :now)"
            ),
            {"now": "2026-01-01 00:00:00"},
        )
        for code in ("ibjjf", "uww", None):
            conn.execute(
                text(
                    "INSERT INTO federation (id, code, name, short_name, scope, disciplines,"
                    " is_active, sort_order, created_at, updated_at, club_id) VALUES"
                    " (:id, :code, 'F', 'F', 'national', '', 1, 0, :now, :now, 'club')"
                ),
                {"id": f"fed-{code}", "code": code, "now": "2026-01-01 00:00:00"},
            )

    command.upgrade(cfg, "heads")
    assert columns("federation_membership") >= NEW
    with engine.connect() as conn:
        rows = dict(conn.execute(text("SELECT id, rank_scales FROM federation")).all())
        assert rows == {"fed-ibjjf": "bjj,bjj_kids", "fed-uww": "sport", "fed-None": None}
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    engine.dispose()
