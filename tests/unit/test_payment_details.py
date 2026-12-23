"""How to pay the club, without I/O: the numbers, the link, the month paid for; and the
migration there and back."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect

from app.core import migrate
from app.core.db import Base
from app.modules.membership.payment_details import (
    _link_valid,
    card_valid,
    grouped,
    iban_valid,
    paid_month,
)
from tests.conftest import make_settings

TABLE = "membership_payment_details"


def iban(body: str = "3052990000026007233566001") -> str:
    """A made-up IBAN with the right check digits."""
    rest = int(body + "301000") % 97  # "UA" is 30 and 10
    return f"UA{98 - rest:02d}{body}"


def test_an_iban_is_checked_by_its_form_and_its_check_digits() -> None:
    good = iban()
    assert len(good) == 29 and iban_valid(good)
    swapped = good[:-3] + "010"  # two digits changed places
    assert swapped != good and not iban_valid(swapped)
    for bad in (
        "",
        good[:-1],
        good + "1",
        good.lower(),
        "DE" + good[2:],
        good[:10] + "\u0661" * 19,
    ):
        assert not iban_valid(bad), bad
    assert grouped(good).replace(" ", "") == good and grouped(good).startswith(good[:4] + " ")


def test_a_card_number_is_checked_by_luhn() -> None:
    # The numbers payment systems publish for tests.
    assert card_valid("4111111111111111") and card_valid("5555555555554444")
    for bad in ("4111111111111112", "4111", "0" * 16, "4111 1111 1111 1111", ""):
        assert not card_valid(bad), bad


@pytest.mark.parametrize(
    ("url", "good"),
    [
        ("https://pay.example.com/club?id=1", True),
        ("https://xn--80ak6aa92e.com/", True),
        ("https://оплата.укр/клуб", True),
        ("https://оплата-1.example.com/", True),
        ("https://p\u0430y.example.com/", False),  # one Cyrillic letter among the Latin
        ("https://xn--py-7kc.example.com/", False),  # the same, as it is sent
        ("https://\uff50ay.example.com/", False),
        ("http://pay.example.com", False),
        ("javascript:alert(1)", False),
        ("https://bank.example@evil.example/", False),
        ("https://", False),
        ("https://localhost/", False),
        ("https://pay.example.com:x/", False),
        ("https://pay.example.com/a b", False),
        ("https://evil.example\\.bank.example/", False),
    ],
)
def test_only_a_plain_https_link_is_taken(url: str, good: bool) -> None:
    assert _link_valid(url) is good


def test_which_month_a_payment_is_for() -> None:
    today = date(2026, 12, 29)
    start, end = date(2026, 11, 30), date(2026, 12, 31)
    assert paid_month(today, start, end, True) == start  # the debt is of that membership
    assert paid_month(today, start, end, False) == date(2027, 1, 1)  # the next one
    assert paid_month(today, start, date(2027, 2, 1), False) == today
    assert paid_month(today, start, date(2026, 12, 1), False) == today  # over already
    assert paid_month(today, None, None, False) == today


def test_the_migration_round_trips(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    engine = create_engine(settings.db_url)
    command.upgrade(cfg, "heads")
    assert inspect(engine).has_table(TABLE)
    command.downgrade(cfg, "membership@membership_0005")
    assert not inspect(engine).has_table(TABLE)
    command.upgrade(cfg, "heads")
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert [d for d in diff if TABLE in str(d)] == []
    engine.dispose()
