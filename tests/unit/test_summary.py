"""Monthly summary: months, borders in the club's zone, the status at a moment, and the
text of the letter (totals only)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from app.core.i18n import Translator, load_catalog
from app.modules.summary.attendance_figures import _average
from app.modules.summary.delivery import compose, month_label
from app.modules.summary.extensions import SummarySection
from app.modules.summary.sections import SECTIONS, _status_at
from app.modules.summary.service import (
    BadMonth,
    Section,
    Summary,
    add_months,
    default_month,
    month_bounds,
    offered_months,
    parse_month,
)
from tests.unit.test_i18n import LOCALE_DIRS

KYIV = ZoneInfo("Europe/Kyiv")
TODAY = date(2026, 3, 1)


@pytest.fixture(scope="module")
def t() -> Translator:
    return Translator("uk", load_catalog("uk", LOCALE_DIRS))


def test_months() -> None:
    assert add_months(date(2026, 1, 1), -1) == date(2025, 12, 1)
    assert add_months(date(2025, 12, 1), 1) == date(2026, 1, 1)
    assert add_months(date(2026, 3, 1), -24) == date(2024, 3, 1)
    assert default_month(TODAY) == date(2026, 2, 1)
    assert default_month(date(2026, 1, 31)) == date(2025, 12, 1)
    months = offered_months(TODAY)
    assert len(months) == 25 and months[0] == date(2026, 3, 1) and months[-1] == date(2024, 3, 1)


def test_parse_month() -> None:
    assert parse_month("", TODAY) == date(2026, 2, 1)
    assert parse_month(None, TODAY) == date(2026, 2, 1)
    assert parse_month("2026-03", TODAY) == date(2026, 3, 1)  # the current month
    assert parse_month("2024-03", TODAY) == date(2024, 3, 1)  # 24 months back
    for bad in ("2026-04", "2024-02", "2026-3", "26-03", "2026-13", "2026-00", "abc", "2026-03-01"):
        with pytest.raises(BadMonth):
            parse_month(bad, TODAY)


def test_month_bounds_are_the_club_midnights() -> None:
    start, end = month_bounds(KYIV, date(2026, 2, 1))
    assert start == datetime(2026, 1, 31, 22, 0, tzinfo=UTC)
    assert end == datetime(2026, 2, 28, 22, 0, tzinfo=UTC)
    # Summer time: March ends at 21:00 UTC.
    assert month_bounds(KYIV, date(2026, 4, 1))[0] == datetime(2026, 3, 31, 21, 0, tzinfo=UTC)


def test_status_at_a_moment() -> None:
    feb10 = datetime(2026, 2, 10, tzinfo=UTC)
    mar5 = datetime(2026, 3, 5, tzinfo=UTC)
    changes = [(feb10, "active", "left", "update"), (mar5, "left", "active", "update")]
    assert _status_at("active", changes, datetime(2026, 2, 1, tzinfo=UTC)) == "active"
    assert _status_at("active", changes, datetime(2026, 3, 1, tzinfo=UTC)) == "left"
    assert _status_at("active", changes, datetime(2026, 4, 1, tzinfo=UTC)) == "active"
    # The record of the creation has no "before": the status of today counts.
    created = [(feb10, None, "paused", "create")]
    assert _status_at("paused", created, datetime(2026, 2, 1, tzinfo=UTC)) == "paused"
    assert _status_at("left", [], feb10) == "left"


def test_average_uses_a_comma() -> None:
    assert _average(0, 0) == "0"
    assert _average(4, 3) == "1,3"
    assert _average(6, 3) == "2"


def _summary(*sections: tuple[SummarySection, dict[str, Any]]) -> Summary:
    return Summary(
        date(2026, 2, 1),
        [
            Section(spec.key, spec.title_key, spec.template, spec.icon, data, spec)
            for spec, data in sections
        ],
    )


def test_the_letter_has_totals_and_the_link_only(t: Translator) -> None:
    athletes, attendance, money = SECTIONS
    fig = {"value": 3, "previous": 2, "change": 1}
    page_only = SummarySection("probe", "summary.title", "x.html", lambda *a: None)
    s = _summary(
        (athletes, {"active": fig, "new": fig, "left": fig, "links": {}}),
        (
            attendance,
            {
                "trainings": fig,
                "present": fig,
                "average": "1,5",
                "average_previous": "1",
                "top": [{"athlete_id": "01X", "name": "Петренко Олена", "count": 9}],
            },
        ),
        (
            money,
            {
                "display": {"received": "1 400 ₴", "previous": "700 ₴", "debt": "600 ₴"},
                "received": "1400",
            },
        ),
        (page_only, {"secret": "Петренко Олена"}),
    )
    composed = compose(t, "Тестовий клуб", s, "https://club.example/summary?month=2026-02")
    assert composed is not None
    subject, text = composed
    assert subject == "Підсумок місяця: Лютий 2026, Тестовий клуб"
    assert "Активні на кінець місяця: 3 (місяцем раніше: 2)" in text
    assert "Отримано за місяць: 1 400 ₴ (місяцем раніше: 700 ₴)" in text
    assert "Борг на сьогодні: 600 ₴" in text
    assert "У середньому на тренуванні: 1,5" in text
    assert text.endswith("Докладніше: https://club.example/summary?month=2026-02")
    # The five who came most are on the page only; a section without lines stays out.
    assert "Петренко" not in text


def test_nothing_to_say_no_letter(t: Translator) -> None:
    assert compose(t, "Клуб", Summary(date(2026, 2, 1)), "/summary") is None
    assert month_label(t, date(2025, 12, 1)) == "Грудень 2025"
