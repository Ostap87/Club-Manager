"""Club options without a database: declarations, values of every kind, the list of time
zones and the clock of a context that knows its zone."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Column, DateTime, MetaData, Table, create_engine, func, select

from app.core import clock, options, timezones
from app.core.context import SYSTEM, ClubContext
from app.core.options import ClubOption, OptionChoice, OptionInvalid, OptionKind


def _option(kind: OptionKind, default: Any, key: str = "sample.thing", **kw: Any) -> ClubOption:
    kw.setdefault("affects", ("all",))
    return ClubOption(key=key, kind=kind, default=default, label_key="l", hint_key="h", **kw)


FLAG = _option(OptionKind.BOOL, False)
LIMIT = _option(OptionKind.INT, 5, min=1, max=10)
MODE = _option(OptionKind.CHOICE, "list", choices=(OptionChoice("list"), OptionChoice("cards")))
NOTE = _option(OptionKind.TEXT, "", max_length=5)


# ---- declarations -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "key", ["timezone", "Core.timezone", "core.time zone", "core.", "core." + "c" * 70]
)
def test_a_key_is_dotted_lower_case_and_short(key: str) -> None:
    with pytest.raises(ValueError, match="key"):
        _option(OptionKind.BOOL, False, key=key)


def test_a_declaration_is_complete() -> None:
    with pytest.raises(ValueError, match="choices"):
        _option(OptionKind.CHOICE, "a")
    with pytest.raises(ValueError, match="min <= max"):
        _option(OptionKind.INT, 1)
    with pytest.raises(ValueError, match="min <= max"):
        _option(OptionKind.INT, 1, min=5, max=1)
    with pytest.raises(ValueError, match="max_length"):
        _option(OptionKind.TEXT, "", max_length=0)


class _Registry:
    """Stands in for the module registry: (module, contribution) pairs."""

    def __init__(self, *items: tuple[str, Any]) -> None:
        self.items = list(items)

    def extensions(self, point: str) -> list[tuple[str, Any]]:
        assert point == options.CLUB_OPTION_EXTENSION_POINT == "club.option"
        return self.items


def test_core_and_modules_declare_and_duplicates_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    mine = _option(OptionKind.BOOL, False, key="membership.freeze")
    monkeypatch.setattr(options, "registry", _Registry(("membership", mine)))
    found = options.declared()
    assert found["membership.freeze"].module == "membership"
    assert found["membership.freeze"].option is mine
    assert found[options.TIMEZONE].module is None  # core's own list
    assert options.find("membership.freeze").option is mine
    with pytest.raises(KeyError):
        options.find("membership.nothing")

    # The same key twice: inside a module, or against core's list.
    monkeypatch.setattr(options, "registry", _Registry(("membership", mine), ("membership", mine)))
    with pytest.raises(RuntimeError, match=r"Duplicate club option membership\.freeze"):
        options.declared()
    monkeypatch.setattr(options, "registry", _Registry())
    monkeypatch.setattr(options, "CORE_OPTIONS", [*options.CORE_OPTIONS, options.CORE_OPTIONS[0]])
    with pytest.raises(RuntimeError, match=r"Duplicate club option core\.timezone"):
        options.declared()


def test_a_key_belongs_to_its_owner_and_a_contribution_is_an_option(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A module cannot declare (or take over) an option of core or of another module.
    foreign = _option(OptionKind.BOOL, False, key="core.secret")
    monkeypatch.setattr(options, "registry", _Registry(("membership", foreign)))
    with pytest.raises(RuntimeError, match=r"must start with 'membership\.'"):
        options.declared()
    monkeypatch.setattr(options, "registry", _Registry(("membership", {"key": "membership.x"})))
    with pytest.raises(TypeError, match="ClubOption"):
        options.declared()


# ---- values of every kind -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("option", "raw", "value"),
    [
        (FLAG, True, True),
        (FLAG, "true", True),
        (FLAG, "on", True),
        (FLAG, 1, True),
        (FLAG, False, False),
        (FLAG, "", False),  # an unticked box sends nothing
        (FLAG, "false", False),
        (LIMIT, 7, 7),
        (LIMIT, " 10 ", 10),
        (LIMIT, "1", 1),
        (MODE, "cards", "cards"),
        (MODE, " list ", "list"),
        (NOTE, "  abc  ", "abc"),
        (NOTE, "", ""),
    ],
)
def test_a_good_value_is_typed(option: ClubOption, raw: object, value: object) -> None:
    cleaned = option.clean(raw)
    assert cleaned == value and type(cleaned) is type(value)
    assert option.accepts(cleaned)


@pytest.mark.parametrize(
    ("option", "raw", "key", "params"),
    [
        (FLAG, "maybe", "validation.invalid_choice", {}),
        (FLAG, 2, "validation.invalid_choice", {}),
        (FLAG, ["true"], "validation.invalid_choice", {}),
        (LIMIT, 0, "admin.options.error.int", {"min": 1, "max": 10}),
        (LIMIT, 11, "admin.options.error.int", {"min": 1, "max": 10}),
        (LIMIT, "abc", "admin.options.error.int", {"min": 1, "max": 10}),
        (LIMIT, "", "admin.options.error.int", {"min": 1, "max": 10}),
        (LIMIT, 2.5, "admin.options.error.int", {"min": 1, "max": 10}),
        (LIMIT, "2.0", "admin.options.error.int", {"min": 1, "max": 10}),
        (LIMIT, True, "admin.options.error.int", {"min": 1, "max": 10}),
        (LIMIT, None, "validation.required", {}),
        (MODE, "grid", "admin.options.error.choice", {}),
        (MODE, "", "admin.options.error.choice", {}),
        (MODE, None, "validation.required", {}),
        # No value at all is not "off" and not an empty text: a form sends "".
        (FLAG, None, "validation.required", {}),
        (NOTE, None, "validation.required", {}),
        (MODE, 1, "admin.options.error.choice", {}),
        (NOTE, "abcdef", "admin.options.error.text", {"max": 5}),
        (NOTE, 5, "validation.invalid_choice", {}),
        (NOTE, {"a": 1}, "validation.invalid_choice", {}),
    ],
)
def test_a_bad_value_is_refused_with_the_reason(
    option: ClubOption, raw: object, key: str, params: dict[str, int]
) -> None:
    with pytest.raises(OptionInvalid) as refused:
        option.clean(raw)
    assert refused.value.errors == {"value": key}
    assert refused.value.params == params


def test_a_stored_value_must_be_of_the_options_own_type() -> None:
    assert not FLAG.accepts(1) and not FLAG.accepts("true")
    assert not LIMIT.accepts(True) and not LIMIT.accepts("5") and not LIMIT.accepts(11)
    assert not MODE.accepts("grid") and not MODE.accepts(None)
    assert not NOTE.accepts("abcdef") and not NOTE.accepts(5)


def test_default_and_choices_may_be_known_only_at_run_time() -> None:
    late = _option(
        OptionKind.CHOICE, lambda: "b", choices=lambda: (OptionChoice("a"), OptionChoice("b"))
    )
    assert late.default_value() == "b"
    assert late.computed_default and not MODE.computed_default
    assert [c.value for c in late.choice_list()] == ["a", "b"]
    assert late.clean("a") == "a"


# ---- time zones ---------------------------------------------------------------------------


@pytest.fixture
def installation(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Set ``SCM_TIMEZONE`` for one test."""

    def set_zone(name: str) -> None:
        monkeypatch.setattr(timezones, "get_settings", lambda: SimpleNamespace(timezone=name))

    set_zone("Europe/Kyiv")
    return set_zone


def test_the_list_has_one_name_per_place(installation: Any) -> None:
    names = timezones.zone_names()
    assert list(names) == sorted(names) and len(set(names)) == len(names)
    assert {"Europe/Kyiv", "Europe/Warsaw", "America/New_York", "Asia/Tokyo", "UTC"} <= set(names)
    # No old spellings and no technical names next to the real ones.
    assert not {"Europe/Kiev", "Poland", "EET", "Etc/GMT+2", "US/Eastern"} & set(names)
    assert len(names) > 300
    assert all(timezones.zone(name) is not None for name in names)  # each one can be used


def test_the_list_without_the_table_of_places(
    installation: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where the tz database comes without its table, names of places are told by their
    first part."""
    monkeypatch.setattr(timezones, "_places", lambda: frozenset())
    timezones.zone_names.cache_clear()
    try:
        names = set(timezones.zone_names())
    finally:
        timezones.zone_names.cache_clear()
    assert {"Europe/Kyiv", "America/New_York", "UTC"} <= names
    assert not {"Poland", "EET", "Etc/GMT+2", "US/Eastern"} & names


def test_the_installations_zone_and_the_nearby_ones_come_first(installation: Any) -> None:
    head, rest = timezones.ordered_zone_names()
    assert head[0] == "Europe/Kyiv" and head.count("Europe/Kyiv") == 1
    assert {"Europe/Warsaw", "Europe/Berlin", "UTC"} <= set(head) and len(head) < 25
    assert list(rest) == sorted(rest) and not set(head) & set(rest)
    assert set(head) | set(rest) == set(timezones.zone_names())

    # Another installation: its zone leads, also when it is an old name the list leaves out.
    installation("Asia/Tokyo")
    assert timezones.ordered_zone_names()[0][:2] == ("Asia/Tokyo", "Europe/Kyiv")
    installation("Europe/Kiev")
    head, rest = timezones.ordered_zone_names()
    assert head[0] == "Europe/Kiev" and "Europe/Kiev" not in rest
    choices = [c.value for c in options.timezone_choices()]
    assert choices[0] == "Europe/Kiev" and len(choices) == len(set(choices))
    assert options.find(options.TIMEZONE).option.default_value() == "Europe/Kiev"


def test_a_wrong_installation_zone_is_utc_and_said_once(
    installation: Any, caplog: pytest.LogCaptureFixture
) -> None:
    installation("Mars/Olympus")
    timezones._reported.discard("Mars/Olympus")
    with caplog.at_level(logging.ERROR, logger="app.core.timezones"):
        assert timezones.installation_zone_name() == "UTC"
        assert timezones.installation_zone() == ZoneInfo("UTC")
    assert len([r for r in caplog.records if "Mars/Olympus" in r.getMessage()]) == 1
    assert timezones.zone("../../etc/passwd") is None and timezones.zone("") is None


# ---- the clock of a context ---------------------------------------------------------------


def test_a_context_that_knows_its_zone_answers_by_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clock, "_utcnow", lambda: datetime(2024, 7, 1, 22, 30, tzinfo=UTC))
    monkeypatch.setattr(clock, "zone_of", lambda club_id: pytest.fail("no lookup is needed"))
    tokyo = ClubContext("club", SYSTEM, zone=ZoneInfo("Asia/Tokyo"))
    new_york = ClubContext("club", SYSTEM, zone=ZoneInfo("America/New_York"))
    assert tokyo.today() == date(2024, 7, 2) and new_york.today() == date(2024, 7, 1)
    assert tokyo.local_now().isoformat() == "2024-07-02T07:30:00+09:00"
    assert new_york.local_now().isoformat() == "2024-07-01T18:30:00-04:00"
    assert tokyo == new_york  # the zone is not a part of the scope


def test_local_now_is_never_stored_or_compared_with_a_column(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Why the name says "local" and the docstrings forbid storing it. Do not "fix" this
    test by storing local time: SQLite's DateTime keeps the digits of the wall clock and
    drops the offset, without converting to UTC. The same instant written as UTC and as
    the club's local time reads back as two different moments, three hours apart here,
    and a query compares those digits. A stored moment is ``app.core.db.utcnow()``."""
    moment = datetime(2024, 7, 1, 22, 30, tzinfo=UTC)
    monkeypatch.setattr(clock, "_utcnow", lambda: moment)
    local = ClubContext("club", SYSTEM, zone=ZoneInfo("Europe/Kyiv")).local_now()
    assert local == moment  # one instant, as Python sees the two values

    table = Table("moment", MetaData(), Column("at", DateTime(timezone=True)))
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            table.create(conn)
            conn.execute(table.insert(), [{"at": moment}, {"at": local}])
            stored_utc, stored_local = conn.scalars(select(table.c.at).order_by(table.c.at))
            # What came back has no zone, and the two are no longer the same moment.
            assert stored_utc.tzinfo is None and stored_local.tzinfo is None
            assert stored_utc == datetime(2024, 7, 1, 22, 30)
            assert stored_local == datetime(2024, 7, 2, 1, 30)
            # A query bound to the local value compares the wall-clock digits: a row
            # written an hour later (in UTC, as rows are) counts as "not after now".
            later = moment + timedelta(hours=1)
            conn.execute(table.delete())
            conn.execute(table.insert(), [{"at": later}])
            assert conn.scalar(select(func.count()).where(table.c.at <= local)) == 1  # wrong
            assert conn.scalar(select(func.count()).where(table.c.at <= moment)) == 0  # right
    finally:
        engine.dispose()
    # And in Python a loaded value cannot even be compared with the aware one.
    with pytest.raises(TypeError):
        _ = stored_utc <= local
