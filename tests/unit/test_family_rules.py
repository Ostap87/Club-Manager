"""Who can be whom in a family, by the cards of the two; the token in a QR code and in
the access log; the tables of the module up and down."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import create_engine, inspect

from app.core import migrate
from app.modules.family import rules
from app.modules.family.router import MaskFamilyToken
from app.modules.family.service import JOIN_PATH, token_of
from tests.conftest import make_settings
from tests.unit.test_requests_migrations import _insert, _rows

TODAY = date(2026, 12, 24)
TOKEN = "a" * 43


@dataclass
class P:
    birth_date: date
    sex: str | None = None


ADULT = P(date(1986, 5, 1), "male")
CHILD = P(date(2014, 5, 1), "male")
TEEN = P(date(2010, 5, 1), "female")


@pytest.mark.parametrize(
    ("kind", "child", "parent", "wrong"),
    [
        ("father", CHILD, ADULT, None),
        ("mother", CHILD, ADULT, "family.error.sex"),
        ("parent", CHILD, P(date(1986, 5, 1)), None),
        # A friend of the same class, or an older one, is nobody's father.
        ("father", CHILD, P(date(2014, 1, 1), "male"), "family.error.parent_minor"),
        ("guardian", CHILD, TEEN, "family.error.parent_minor"),
        ("father", TEEN, P(date(2005, 1, 1), "male"), "family.error.gap"),
        ("guardian", TEEN, P(date(2005, 1, 1), "male"), rules.GUARDIAN_GAP),
        # Sixteen years to the day, and one day less.
        ("father", CHILD, P(date(1998, 5, 1), "male"), None),
        ("father", CHILD, P(date(1998, 5, 2), "male"), "family.error.gap"),
        ("father", ADULT, CHILD, "family.error.parent_minor"),
        ("sibling", CHILD, TEEN, None),
        ("relative", CHILD, ADULT, None),
        ("friend", CHILD, ADULT, "family.error.choice"),
    ],
)
def test_who_can_be_whom(kind: str, child: P, parent: P, wrong: str | None) -> None:
    assert rules.problem(kind, child, parent, TODAY) == wrong


def test_words_and_choices() -> None:
    assert "child" not in rules.choices_for(TEEN, TODAY)
    assert "child" in rules.choices_for(ADULT, TODAY)
    assert rules.kind_of("child", ADULT) == "father"
    assert rules.kind_of("child", P(date(1986, 1, 1))) == "parent"
    assert rules.kind_of("ward", ADULT) == "guardian"
    assert rules.word("father", of_child=True, sex="female") == "family.word.child.female"
    assert rules.word("father", of_child=False, sex="male") == "family.word.father"
    assert rules.word("sibling", of_child=False, sex=None) == "family.word.sibling"


def test_token_of_a_code() -> None:
    assert token_of(f"https://club.example{JOIN_PATH}{TOKEN}") == TOKEN
    assert token_of(f"https://club.example{JOIN_PATH}{TOKEN}/") == TOKEN
    for other in ("", "123456", TOKEN, f"{JOIN_PATH}short", f"{JOIN_PATH}{TOKEN}?x=1"):
        assert token_of(other) is None


def test_the_access_log_has_no_token() -> None:
    for path in (
        f"/my/family/join/{TOKEN}",
        f"/login?next=/my/family/join/{TOKEN}",
        f"/login?next=%2Fmy%2Ffamily%2Fjoin%2F{TOKEN}",
        f"/login?next=%2fmy%2ffamily%2fjoin%2f{TOKEN}&a=1",
    ):
        record = logging.LogRecord("uvicorn.access", 20, "", 0, "%s %s", ("GET", path), None)
        assert MaskFamilyToken().filter(record)
        assert TOKEN not in record.getMessage() and "***" in record.getMessage()


def test_migration_up_and_down(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    engine = create_engine(settings.db_url)
    command.upgrade(cfg, "heads")
    _insert(engine, "club", id="club")
    for person in ("child", "parent"):
        _insert(engine, "athlete", id=person, club_id="club")
    _insert(engine, "family_invite", id="i", club_id="club", athlete_id="child")
    _insert(
        engine, "family_relation", id="r", club_id="club", athlete_id="child", other_id="parent"
    )
    command.downgrade(cfg, "family@base")
    assert not {"family_invite", "family_relation"} & set(inspect(engine).get_table_names())
    assert _rows(engine, "SELECT id FROM athlete ORDER BY id") == [("child",), ("parent",)]
    command.upgrade(cfg, "heads")
    assert "family_relation" in inspect(engine).get_table_names()
    engine.dispose()
