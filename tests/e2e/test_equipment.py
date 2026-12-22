"""The club's equipment through the browser: add a thing, give it to an athlete from the
profile, see it overdue, take it back; and the pages fit a phone in both themes."""

from __future__ import annotations

import re
from datetime import date, timedelta

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import server_day
from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e

OVERFLOW = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
LONG = "Захисний-нагрудник-подовжений-для-важкої-вагової-категорії"


def _add(page: Page, name: str, number: str) -> str:
    page.goto("/equipment/items/new")
    page.fill("#f-name", name)
    page.fill("#f-size", "A2")
    page.fill("#f-inventory_number", number)
    page.locator("[data-equipment-item-form] button[type=submit]").click()
    expect(page).to_have_url(re.compile(r"/equipment/items/[0-9A-Z]{26}$"))
    return page.url


def test_a_thing_is_given_and_taken_back(page: Page) -> None:
    login(page)
    today = server_day()
    birth = date(today.year - 20, 3, 3).isoformat()
    profile = create_athlete(page, "Екіпований", "Олег", birth)
    item = _add(page, "Кімоно E2E", "e2e-1")
    expect(page.locator("main")).to_contain_text("E2E-1")

    page.goto(profile)
    page.locator("a[href*='/equipment/issues/new']").first.evaluate("a => a.click()")
    page.select_option("#f-item_id", item.rsplit("/", 1)[1])
    page.fill("#f-issued_on", (today - timedelta(days=9)).isoformat())
    page.fill("#f-due_on", (today - timedelta(days=2)).isoformat())
    page.fill("#f-deposit", "500")
    page.locator("[data-equipment-issue-form] button[type=submit]").click()
    expect(page).to_have_url(re.compile(r"/athletes/[0-9A-Z]{26}#equipment$"))
    given = page.locator("[data-equipment-given]")
    expect(given).to_be_visible()
    expect(given).to_contain_text("Кімоно E2E")
    expect(given).to_contain_text("Прострочено")

    page.goto("/equipment/issues?status=overdue")
    row = page.locator("[data-equipment-issue]", has_text="Екіпований")
    row.locator("a[href$='/return']").click()
    expect(page.locator("[data-return-deposit]")).to_contain_text("500")
    page.select_option("#f-condition", "worn")
    page.locator("[data-equipment-return-form] button[type=submit]").click()
    expect(page).to_have_url(item)
    expect(page.locator("[data-equipment-now]")).to_have_attribute("data-equipment-now", "free")
    expect(page.locator("[data-equipment-history]")).to_contain_text("Екіпований")


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_pages_fit_a_phone(page: Page, scheme: str) -> None:
    login(page)
    today = server_day()
    birth = date(today.year - 20, 3, 3).isoformat()
    last = f"Довгопрізвищенко-Найдовший{scheme.title()}"
    who = create_athlete(page, last, "Олександр", birth).rsplit("/", 1)[1]
    # The header of the profile has its own width with a long name: the block adds nothing.
    page.set_viewport_size({"width": 360, "height": 844})
    profile_overflow = page.evaluate(OVERFLOW)
    page.set_viewport_size({"width": 1280, "height": 844})
    item = _add(page, LONG, f"Ш-{scheme}-0001")
    page.goto(f"/equipment/issues/new?item={item.rsplit('/', 1)[1]}&athlete={who}")
    page.fill("#f-due_on", (today + timedelta(days=5)).isoformat())
    page.fill("#f-deposit", "1500,50")
    page.fill("#f-note", "Ш" * 120)
    page.locator("[data-equipment-issue-form] button[type=submit]").click()
    expect(page).to_have_url(item)
    link = page.locator("a[href*='/return']").get_attribute("href")
    assert link is not None
    issue = link.split("?")[0]
    page.emulate_media(color_scheme="dark" if scheme == "dark" else "light")
    for width in (360, 390):
        page.set_viewport_size({"width": width, "height": 844})
        for path in (
            "/equipment",
            "/equipment/items/new",
            item,
            "/equipment/issues",
            "/equipment/issues/new",
            issue.replace("/return", "/edit"),
            issue,
        ):
            page.goto(path)
            assert page.evaluate(OVERFLOW) <= 0, f"{path} at {width}"
        # The style with the widest letters.
        page.goto(issue)
        page.evaluate("document.documentElement.dataset.style = 'contrast'")
        assert page.evaluate(OVERFLOW) <= 0, f"return form in contrast at {width}"
        page.goto(f"/athletes/{who}#equipment")
        assert page.evaluate(OVERFLOW) <= max(profile_overflow, 0)
        name = page.locator("[data-equipment-given] li a", has_text=LONG).bounding_box()
        assert name is not None and name["width"] > 150  # not squeezed by the buttons
