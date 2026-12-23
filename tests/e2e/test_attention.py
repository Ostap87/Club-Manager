"""«Потребує уваги» in a real browser: an item is postponed and returned, its button opens
the page where the matter is settled, and the page fits a phone of 360 px."""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import server_day
from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e

LONG = "Задовгопрізвищенко-Неперенощувальна"


def _debt(page: Page) -> str:
    """An athlete with a long name and an unpaid membership; the athlete's id."""
    url = create_athlete(page, LONG, "Олександра", date(server_day().year - 20, 3, 3).isoformat())
    csrf = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    headers = {"X-CSRF-Token": csrf}
    plan = page.request.post(
        "/api/v1/membership/plans",
        data={"name": "Тарифний E2E", "price": "1200", "duration_months": 1},
        headers=headers,
    )
    assert plan.status == 201, plan.text()
    athlete_id = url.rsplit("/", 1)[-1]
    body = {
        "athlete_id": athlete_id,
        "plan_id": plan.json()["id"],
        "end_date": (server_day() + timedelta(days=3)).isoformat(),
    }
    r = page.request.post("/api/v1/membership", data=body, headers=headers)
    assert r.status == 201, r.text()
    return athlete_id


def _fits(page: Page) -> None:
    wide = page.evaluate(
        "document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert wide <= 0, f"{page.url}: {wide} px too wide"


def test_a_debt_is_postponed_returned_and_opened(page: Page) -> None:
    login(page)
    _debt(page)
    page.goto("/")
    block = page.locator("[data-attention-widget]")
    expect(block).to_contain_text(LONG)
    page.locator("[data-attention-all]").click()
    expect(page).to_have_url(re.compile(r"/attention$"))
    for width in (390, 360):
        page.set_viewport_size({"width": width, "height": 844})
        page.goto("/attention")
        _fits(page)
        item = page.locator('[data-attention-item="membership.debt"]', has_text=LONG)
        expect(item).to_be_visible()
        # The whole name is readable, not cut.
        name = item.locator("p").first
        assert name.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
        item.locator("[data-attention-snooze] summary").click()
        expect(item.locator("input[type=date]")).to_be_visible()
        _fits(page)

    # An address or a chat name without a space, in every line of an item.
    grow = "(els, text) => els.forEach(e => { e.textContent = text })"
    for path, lines in (
        ("/", "[data-attention-widget] li .font-medium"),
        ("/attention", "[data-attention-item] p > span:not(.dot):not(.badge)"),
    ):
        page.goto(path)
        page.locator(lines).evaluate_all(grow, "very.long.address." * 6 + "@example.com")
        _fits(page)
    page.goto("/attention")
    item = page.locator('[data-attention-item="membership.debt"]').first
    item.locator("[data-attention-snooze] summary").click()

    item.locator("[data-attention-snooze] button[type=submit]").click()
    expect(page).to_have_url(re.compile(r"/attention$"))
    expect(page.locator('[data-attention-item="membership.debt"]')).to_have_count(0)
    page.locator('[data-attention-tab="snoozed"]').click()
    aside = page.locator('[data-attention-item="membership.debt"]', has_text=LONG)
    expect(aside.locator("[data-attention-until]")).to_be_visible()
    _fits(page)
    aside.locator("[data-attention-reopen]").click()
    page.goto("/attention")
    item = page.locator('[data-attention-item="membership.debt"]', has_text=LONG)
    item.locator("[data-attention-act]").click()
    expect(page).to_have_url(re.compile(r"/membership/[^/]+$"))
