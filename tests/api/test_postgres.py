"""On a real PostgreSQL server only (``--test-database``, see ``tests/support/postgres.py``):
the migrations there and back, and that the tests really run where they were sent."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, inspect
from sqlalchemy.orm import Session

from app.core import migrate
from app.core.db import Base
from tests.conftest import make_settings
from tests.support import postgres

pytestmark = pytest.mark.skipif(
    "postgres.server is None", reason=f"no PostgreSQL server ({postgres.OPTION})"
)


@pytest.fixture
def empty() -> Iterator[tuple[str, Engine]]:
    assert postgres.server is not None
    url = postgres.server.empty()
    engine = create_engine(url)
    yield url, engine
    engine.dispose()


def _shape(engine: Engine) -> dict[str, tuple[set[str], set[str], set[str], set[str]]]:
    """Every table with the names of its columns, indexes, unique rules and foreign keys."""
    look = inspect(engine)
    return {
        table: (
            {str(c["name"]) + str(c["type"]) + str(c["nullable"]) for c in look.get_columns(table)},
            {str(i["name"]) for i in look.get_indexes(table)},
            {str(u["name"]) for u in look.get_unique_constraints(table)},
            {str(f["name"]) for f in look.get_foreign_keys(table)},
        )
        for table in look.get_table_names()
        if table != "alembic_version"
    }


def test_all_migrations_from_nothing_back_and_again(
    empty: tuple[str, Engine], tmp_path: Path
) -> None:
    url, engine = empty
    cfg = migrate.alembic_config(make_settings(tmp_path, database_url=url))
    cfg.attributes["no_logging"] = True

    command.upgrade(cfg, "heads")
    with engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
    first = _shape(engine)
    assert len(first) > 100

    command.downgrade(cfg, "base")
    assert _shape(engine) == {}

    command.upgrade(cfg, "heads")
    assert _shape(engine) == first


def test_the_application_of_the_tests_is_on_postgresql(db: Session) -> None:
    assert db.get_bind().dialect.name == "postgresql"


def test_a_value_the_database_refuses_is_a_refusal_not_a_failure(
    admin_client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    body = {"last_name": "Коваль\x00", "first_name": "Юрій", "birth_date": "2000-01-01"}
    answer = admin_client.post("/api/v1/athletes", json=body)
    assert answer.status_code == 422, answer.text
    assert "the database refused a value" in caplog.text and "Коваль" not in caplog.text
    # The next request finds the connection in order.
    assert admin_client.get("/api/v1/athletes").status_code == 200
