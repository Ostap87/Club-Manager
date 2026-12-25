"""What happened to an athlete and when, on a phone: the filter changes the list in place,
"more" adds a portion, a line leads to its record and «Back» to the same list, nothing
runs off the narrow screen."""

from __future__ import annotations

from datetime import timedelta

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.conftest import club_day
from tests.e2e.test_attendance import _api
from tests.e2e.test_attendance_picture import _fits
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e


def test_the_history_on_a_phone(page: Page, browser: Browser, base_url: str) -> None:
    login(page)
    who = str(
        _api(
            page,
            "POST",
            "/api/v1/athletes",
            {"last_name": "Історичний", "first_name": "Приклад", "birth_date": "1999-09-09"},
        )["id"]
    )
    today = club_day()
    cup = str(
        _api(
            page,
            "POST",
            "/api/v1/tournaments",
            {
                "name": "Дуже довга назва відкритого весняного кубка міста",
                "starts_on": (today + timedelta(days=20)).isoformat(),
            },
        )["id"]
    )
    _api(page, "POST", f"/api/v1/athletes/{who}/registrations", {"tournament_id": cup})
    for i in range(22):
        day = (today - timedelta(days=i + 1)).isoformat()
        body: dict[str, object] = {"event_name": f"Старт {i}", "event_date": day, "place": 1}
        _api(page, "POST", f"/api/v1/athletes/{who}/results", body)

    context = browser.new_context(
        base_url=base_url,
        viewport={"width": 360, "height": 740},
        is_mobile=True,
        has_touch=True,
        color_scheme="dark",
        storage_state=page.context.storage_state(),
    )
    try:
        phone = context.new_page()
        errors: list[str] = []
        phone.on("pageerror", lambda e: errors.append(str(e)))
        phone.goto(f"/athletes/{who}?tab=history")
        shown = phone.locator("[data-events]")
        lines = shown.locator("[data-event]")
        expect(lines).to_have_count(20)
        expect(lines.first).to_contain_text("Дуже довга назва")
        _fits(phone, "all")
        phone.locator("#ev-more").tap()
        expect(phone.locator("a#ev-more")).to_have_count(0)
        expect(phone.locator("p#ev-more")).to_be_focused()
        assert lines.count() >= 23
        phone.locator("#ev-kind-competition").tap()
        expect(shown).to_have_attribute("data-events", "competition")
        expect(lines).to_have_count(20)
        _fits(phone, "one kind")
        assert "tab=history" in phone.url and phone.url.endswith("&kind=competition")
        phone.locator("#ev-more").tap()
        expect(lines).to_have_count(23)
        lines.first.get_by_role("link").tap()
        phone.wait_for_url(f"**/tournaments/{cup}")
        # «Back»: the same kind and as many lines as there were.
        phone.go_back()
        expect(shown).to_have_attribute("data-events", "competition")
        expect(lines).to_have_count(23)
        expect(lines.first).to_be_visible()
        assert errors == []
    finally:
        context.close()
