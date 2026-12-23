"""Choosing athletes and acting on all of them in a real browser: the cards and the action
bar on a phone 360 px wide, the row of actions on a wide screen, the confirmation."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.conftest import SERVER_ZONE
from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e


def _fits(page: Page) -> None:
    """The page is no wider than the screen; says what sticks out."""
    # Not innerWidth: on a phone it grows with a page that is too wide.
    size = page.viewport_size
    assert size
    wide = page.evaluate("document.documentElement.scrollWidth") - size["width"]
    if wide > 0:
        out = page.evaluate(
            """edge => [...document.querySelectorAll("main *, header *, nav *")]
                .filter(e => e.getBoundingClientRect().right > edge + 1)
                .slice(0, 12).map(e => e.tagName + "." + e.className + "#" + e.id)""",
            size["width"],
        )
        raise AssertionError(f"{page.url} scrolls sideways by {wide} px: {out}")


def _clear(page: Page) -> None:
    token = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    page.request.delete("/api/v1/athletes/selection", headers={"X-CSRF-Token": token})


def test_a_phone_chooses_athletes_and_changes_their_status(browser: Browser, base_url: str) -> None:
    context = browser.new_context(
        base_url=base_url,
        viewport={"width": 360, "height": 740},
        has_touch=True,
        is_mobile=True,
        timezone_id=SERVER_ZONE,
    )
    page = context.new_page()
    login(page)
    for first in ("Перший", "Другий"):
        create_athlete(page, "Гуртовий-Довгопрізвищенко", first, "1995-05-05")
    _clear(page)
    page.goto("/athletes?q=Гуртовий")
    expect(page.locator("[data-bulk-bar]")).to_have_count(0)
    boxes = page.locator(".athlete-pick-box")
    expect(boxes).to_have_count(2)
    target = boxes.first.bounding_box()
    assert target and target["width"] >= 44 and target["height"] >= 44
    boxes.first.click()  # chooses, does not open the card
    bar = page.locator("[data-bulk-bar]")
    expect(bar).to_contain_text("Вибрано: 1")
    expect(page).to_have_url(re.compile(r"/athletes\?"))
    page.locator("[data-select-page]").click()
    expect(bar).to_contain_text("Вибрано: 2")
    _fits(page)
    # The bar stands above the bottom bar of the phone, not under it.
    box = bar.bounding_box()
    nav = page.locator("[data-bottom-nav], .bottom-nav").first
    if box and nav.count() and nav.is_visible():
        under = nav.bounding_box()
        assert under and box["y"] + box["height"] <= under["y"] + 1

    menu = page.locator("[data-bulk-menu]")
    menu.locator("summary").click()
    item = menu.get_by_role("link", name="Змінити статус")
    expect(item).to_be_visible()
    page.keyboard.press("Escape")
    expect(item).to_be_hidden()
    menu.locator("summary").click()
    _fits(page)
    item.click()
    expect(page).to_have_url(re.compile(r"/athletes/bulk/status$"))
    _fits(page)
    page.select_option("select[name=status]", "paused")
    page.locator("[data-bulk-form] button[type=submit]").click()
    expect(page.locator("[data-bulk-changes] li")).to_have_count(2)
    _fits(page)
    page.locator("[data-bulk-confirm] button[type=submit]").click()
    expect(page).to_have_url(re.compile(r"/athletes$"))
    page.goto("/athletes?q=Гуртовий")
    expect(page.locator("[data-athlete-card]", has_text="На паузі")).to_have_count(2)
    page.locator("[data-bulk-clear] button").click()
    expect(page.locator("[data-bulk-bar]")).to_have_count(0)
    context.close()


def test_a_wide_screen_shows_the_actions_in_a_row(page: Page) -> None:
    login(page)
    create_athlete(page, "Широкий", "Екран", "1994-04-04")
    _clear(page)
    page.goto("/athletes?view=table&q=Широкий")
    page.locator("[data-select-athlete]").first.check()
    row = page.locator(".bulk-bar-row")
    expect(row.locator("[data-bulk-action=group]")).to_be_visible()
    expect(row.locator("[data-bulk-action=export]")).to_be_visible()
    expect(page.locator("[data-bulk-menu]")).to_be_hidden()
    # The choice outlives a filter: the bar does not go with the results.
    page.goto("/athletes?q=немаєтакого")
    expect(page.locator("[data-bulk-bar]")).to_contain_text("Вибрано: 1")
    _clear(page)


def test_a_phone_writes_to_the_chosen(browser: Browser, base_url: str) -> None:
    context = browser.new_context(
        base_url=base_url,
        viewport={"width": 360, "height": 740},
        has_touch=True,
        is_mobile=True,
        timezone_id=SERVER_ZONE,
    )
    page = context.new_page()
    login(page)
    create_athlete(page, "Листовний", "Адресат", "1995-05-05")
    _clear(page)
    page.goto("/athletes?q=Листовний")
    page.locator(".athlete-pick-box").first.click()
    menu = page.locator("[data-bulk-menu]")
    menu.locator("summary").click()
    menu.get_by_role("button", name="Написати").click()
    expect(page).to_have_url(re.compile(r"/broadcasts/[0-9A-Z]{26}/edit$"))
    expect(page.locator("input[name=athletes]:checked")).to_have_count(1)
    _fits(page)
    _clear(page)
    context.close()
