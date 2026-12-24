"""The shared filters of the lists (app/core/filters.py), the form names are compared in
(app/core/names.py) and what the access log keeps of an address."""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

import pytest

from app.core.filters import QUICK, SWITCH, Field, FilterBar, Option, day, number, read
from app.core.i18n import Translator, load_catalog
from app.core.names import fold_name, sort_key
from app.core.web.log_mask import MaskPersonalQuery, mask
from app.modules.athletes.queries import typed_birth


@pytest.mark.parametrize(
    "typed",
    [
        "Мар'яна",
        "мар’яна",
        "МАРʼЯНА",
        "мар`яна",
        "Марʹяна",
        "мар´яна",
        "Мapʼянa",
        "Маряна",
        "Mар'яна",
        "Мар’я\u0301на",
    ],
)
def test_one_name_in_any_spelling(typed: str) -> None:
    assert fold_name(typed) == "маряна"


def test_folding_keeps_what_differs() -> None:
    assert fold_name("Нечуй–Левицький") == fold_name("нечуй левицький") == "нечуй левицький"
    assert fold_name("Ґалаґан") == "галаган"
    assert fold_name("и\u0306") == "й"  # two signs of a file from a Mac
    assert fold_name("Іван") != fold_name("Иван")
    # A Latin word stays Latin.
    assert fold_name("Max O'Connor") == "max oconnor"
    assert fold_name("  '’ ") == ""


def test_names_stand_in_the_order_of_the_alphabet() -> None:
    names = ["Абрамів", "Гай", "Ґалаґан", "Єсенчук", "Жук", "Івась", "Їжак", "Йосипів", "Яценко"]
    assert sorted(reversed(names), key=sort_key) == names
    assert sort_key("Бут Ян") < sort_key("Бута Ян")  # a space before any letter
    assert sort_key("Шевчук").isascii()


@pytest.mark.parametrize(
    ("typed", "found"),
    [
        ("2012", (date(2012, 1, 1), date(2012, 12, 31))),
        ("02.2012", (date(2012, 2, 1), date(2012, 2, 29))),
        ("5.3.2012", (date(2012, 3, 5), date(2012, 3, 5))),
        ("31.02.2012", None),
        ("0671112233", None),
        ("Петренко 2012", None),
    ],
)
def test_a_birth_date_as_it_is_typed(typed: str, found: Any) -> None:
    assert typed_birth(typed) == found


def test_nonsense_in_the_address_is_nothing() -> None:
    assert number("5,5") == 5.5
    for raw in ("nan", "inf", "-inf", "1e999", "x", ""):
        assert number(raw) is None, raw
    assert day("2012-02-30") is None and day("0001-01-01") is None and day("9999-12-31") is None


T = Translator("uk", load_catalog("uk"))
FIELDS = [
    Field("club", "Клуб", "multi", (Option("a", "А"), Option("b", "Б")), place=SWITCH),
    Field("plan", "Тариф", "choice", (Option("p1", "Місячний"), Option("p2", "Річний")), QUICK),
    Field("tags", "Мітки", "multi", (Option("t1", "Перша"), Option("t2", "Друга")), "other"),
    Field("w", "Вага", "range", place="training", ends=("wmin", "wmax"), unit="кг"),
    Field("born", "Дата народження", "dates", place="person", param="f.born"),
    Field("cab", "Кабінет", "bool", place="person"),
]


def _bar(**params: Any) -> FilterBar:
    given = {k: v if isinstance(v, list) else [v] for k, v in params.items()}
    given = {k.replace("__", "."): v for k, v in given.items()}
    return FilterBar("x", "/x", FIELDS, given, T, placeholder="Пошук", keep=[("tab", "all")])


def test_the_bar_reads_only_what_it_offers() -> None:
    bar = _bar(plan="p9", tags=["t1", "zz", "t1"], cab="maybe", other="1", wmin="90", wmax="60")
    assert bar.values == {"tags": ["t1"], "w": [60.0, 90.0]}
    assert (bar.count, bar.more_count) == (2, 2)
    assert not _bar().narrowed and _bar(q="  ").q == ""


def test_every_chip_takes_away_only_itself() -> None:
    bar = _bar(q="Бойко", plan="p1", tags=["t1", "t2"], wmin="60", f__born__min="2010-01-01")
    chips = {c.text: c for c in bar.chips}
    assert list(chips) == [
        "Пошук: «Бойко»",
        "Тариф: Місячний",
        "Мітки: Перша",
        "Мітки: Друга",
        "Вага: від 60 кг",
        "Дата народження: від 01.01.2010",
    ]
    gone = chips["Мітки: Перша"].href
    assert "tags=t2" in gone and "tags=t1" not in gone and "plan=p1" in gone and "tab=all" in gone
    assert "wmin" not in chips["Вага: від 60 кг"].href
    assert chips["Вага: від 60 кг"].names == "wmin wmax"
    # What is kept (the tab) stays when everything is reset, and another tab keeps the rest.
    assert bar.reset_url == "/x?tab=all"
    assert "tab=new" in bar.address(tab="new") and "plan=p1" in bar.address(tab="new")


def test_a_switch_shows_one_choice_itself() -> None:
    assert _bar(club="a").chips == [] and _bar(club="a").count == 0
    assert [c.text for c in _bar(club=["a", "b"]).chips] == ["Клуб: А", "Клуб: Б"]


def test_ends_of_a_range_change_places() -> None:
    born = {"f.born.min": ["2012-05-01"], "f.born.max": ["2010-05-01"]}
    assert read(born, FIELDS[4]) == {"min": "2010-05-01", "max": "2012-05-01"}


def test_the_log_keeps_no_name() -> None:
    line = "/athletes?q=%D0%91%D0%BE%D0%B9&status=active&f.born.min=2010-01-01&phone=067"
    assert mask(line) == "/athletes?q=***&status=active&f.born.min=***&phone=***"
    for back in ("/login?next=/athletes%3Fq%3D%25D0%2591", "/x?a=1&next=%2Fathletes%253Fq%253DB"):
        assert mask(back).endswith("***") and "%25D0" not in mask(back) and "athletes" in mask(back)
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "x",
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:1", "GET", line, "1.1", 200),
        None,
    )
    assert MaskPersonalQuery().filter(record)
    assert "%D0" not in record.getMessage() and "status=active" in record.getMessage()
