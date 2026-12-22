"""Discounts without I/O: the rounding rule, never below zero, who is one family; and the
migration: every existing membership keeps its price."""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect

from app.core import migrate
from app.core.db import Base
from app.modules.athletes.family import families
from app.modules.membership.discounts import discount_of, fmt_percent
from app.modules.membership.models import DiscountRule
from tests.conftest import make_settings

NOW = "2026-01-01 00:00:00"


@pytest.mark.parametrize(
    ("kind", "value", "base", "expected"),
    [
        ("percent", "10", "1200", "120.00"),
        ("percent", "15", "999.99", "150.00"),  # 149.9985 -> up
        ("percent", "10", "0.05", "0.01"),  # 0.005: half goes up
        ("percent", "33.33", "100", "33.33"),
        ("percent", "100", "950.50", "950.50"),
        ("percent", "10", "0", "0.00"),
        ("amount", "200", "1200", "200"),
        ("amount", "200", "150", "150"),  # never more than the price
    ],
)
def test_the_discount_is_rounded_half_up_and_never_above_the_base(
    kind: str, value: str, base: str, expected: str
) -> None:
    rule = DiscountRule(kind=kind, value=Decimal(value))
    amount = discount_of(rule, Decimal(base))
    assert amount == Decimal(expected)
    assert Decimal(base) - amount >= 0


def test_percent_is_written_without_empty_zeros() -> None:
    assert fmt_percent(Decimal("10.00")) == "10\u00a0%"
    assert fmt_percent(Decimal("7.50")) == "7,5\u00a0%"
    assert fmt_percent(Decimal("100")) == "100\u00a0%"


def test_families_are_joined_by_common_keys_and_through_a_chain() -> None:
    links = [("a", "m1"), ("b", "m1"), ("b", "f1"), ("c", "f1"), ("d", "m2"), ("gone", "m2")]
    found = families(links, {"a", "b", "c", "d"})
    assert found == [frozenset({"a", "b", "c"})]
    # Somebody who left the club joins nobody.
    assert families(links, {"a", "c", "d"}) == []


def test_the_migration_keeps_every_price_and_round_trips(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    db = Path(str(cfg.get_main_option("sqlalchemy.url")).removeprefix("sqlite:///"))
    engine = create_engine(settings.db_url)
    command.upgrade(cfg, "heads")
    command.downgrade(cfg, "membership@membership_0004")
    assert "base_price" not in {c["name"] for c in inspect(engine).get_columns("membership")}
    with sqlite3.connect(db) as c:
        c.execute(
            "INSERT INTO club (id, name, slug, settings, created_at, updated_at)"
            " VALUES ('C1', 'C1', 'c1', '{}', ?, ?)",
            (NOW, NOW),
        )
        c.execute(
            "INSERT INTO athlete (id, club_id, first_name, last_name, birth_date, status,"
            " consent_given, search_text, sort_name, created_at, updated_at)"
            " VALUES ('A1', 'C1', 'I', 'B', '2000-01-01', 'active', 0, 'x', 'x', ?, ?)",
            (NOW, NOW),
        )
        c.execute(
            "INSERT INTO membership_plan (id, club_id, name, price, currency, is_active,"
            " sort_order, created_at, updated_at)"
            " VALUES ('P1', 'C1', 'P', 1200, 'UAH', 1, 1, ?, ?)",
            (NOW, NOW),
        )
        for mid, price, deleted in (("M1", 1200, None), ("M2", 949.5, None), ("M3", 0, NOW)):
            c.execute(
                "INSERT INTO membership (id, club_id, athlete_id, plan_id, start_date, end_date,"
                " price, currency, sessions_before, created_at, updated_at, deleted_at)"
                " VALUES (?, 'C1', 'A1', 'P1', '2026-01-01', '2026-01-31', ?, 'UAH', 0, ?, ?, ?)",
                (mid, price, NOW, NOW, deleted),
            )
        c.execute(
            "INSERT INTO membership_payment (id, club_id, membership_id, athlete_id, paid_on,"
            " amount, method, created_at, updated_at)"
            " VALUES ('Y1', 'C1', 'M1', 'A1', '2026-01-02', 500, 'cash', ?, ?)",
            (NOW, NOW),
        )
    command.upgrade(cfg, "heads")
    with sqlite3.connect(db) as c:
        rows = c.execute(
            "SELECT id, price, base_price, discount_amount, discount_name FROM membership"
            " ORDER BY id"
        ).fetchall()
        assert rows == [
            ("M1", 1200, 1200, 0, None),
            ("M2", 949.5, 949.5, 0, None),
            ("M3", 0, 0, 0, None),
        ]
        c.execute("UPDATE membership SET price = 1080, discount_amount = 120 WHERE id = 'M1'")
    with engine.connect() as conn:
        context = MigrationContext.configure(conn, opts={"compare_type": True})
        tables = {t for t in Base.metadata.tables if t.startswith("membership")}
        diff = [
            d
            for d in compare_metadata(context, Base.metadata)
            if isinstance(d, tuple) and any(t in str(d) for t in tables)
        ]
        assert diff == []
    # Back again: the total stays what the athlete owes, the payment stays.
    command.downgrade(cfg, "membership@membership_0004")
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT price FROM membership WHERE id = 'M1'").fetchone() == (1080,)
        assert c.execute("SELECT count(*) FROM membership_payment").fetchone() == (1,)
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    command.upgrade(cfg, "heads")
