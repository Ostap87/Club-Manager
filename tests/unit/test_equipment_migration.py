"""equipment_0001: up, down to the base of the branch, up again, no difference from the
models; and the rule "one thing, one open issue" as PostgreSQL gets it."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Index, Table, create_engine, inspect, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateIndex

from app.core import migrate
from app.core.db import Base
from app.core.models import User
from app.modules.equipment.models import EquipmentIssue, EquipmentItem
from app.modules.notifications.cabinet import KINDS as CABINET_KINDS
from app.modules.notifications.models import NotificationPref
from app.modules.notifications.rules import KINDS as STAFF_KINDS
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


def test_the_new_kind_reaches_those_who_had_every_kind(tmp_path: Path) -> None:
    """Settings saved before the module: a full choice (staff, cabinet) gets the kind, a
    partial or an empty one stays, and the downgrade takes the kind away."""
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    engine = create_engine(settings.db_url)
    command.upgrade(cfg, "heads")
    command.downgrade(cfg, "equipment@base")
    old = [k for k in STAFF_KINDS if k != "equipment_return"]
    cabinet = [k for k in CABINET_KINDS if k != "equipment_return"]
    saved = {
        "staff": old,
        "before-teams": [k for k in old if k != "team_departure"],
        "cabinet": cabinet,
        "partial": ["birthday", "custom"],
        "no-insurance": [k for k in cabinet if k != "insurance_expiring"],
        "none": [],
    }
    with Session(engine) as s:
        for name, kinds in saved.items():
            user = User(username=name, display_name=name, password_hash="x")
            s.add(user)
            s.flush()
            s.add(NotificationPref(user_id=user.id, kinds=kinds, channels=["in_app"]))
        s.commit()

    def told() -> dict[str, bool]:
        with Session(engine) as s:
            rows = s.execute(
                select(User.username, NotificationPref.kinds).join(
                    NotificationPref, NotificationPref.user_id == User.id
                )
            ).all()
        for name, kinds in rows:
            assert [k for k in kinds if k != "equipment_return"] == saved[name]
        return {name: "equipment_return" in kinds for name, kinds in rows}

    command.upgrade(cfg, "heads")
    full = {"staff", "before-teams", "cabinet"}
    assert told() == {name: name in full for name in saved}
    command.downgrade(cfg, "equipment@base")
    assert not any(told().values())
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
