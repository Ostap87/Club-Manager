"""Settings pages in a browser: the cloud page fits a phone, and «Інший…» of the time
zone takes the focus to «Частина світу» at every width."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, expect

from tests.e2e.conftest import open_folds
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

OVERFLOW = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
ZONE = "[data-option='core.timezone']"


def test_the_cloud_page_does_not_scroll_sideways_on_a_phone(
    browser: Browser, base_url: str
) -> None:
    context = browser.new_context(base_url=base_url, viewport={"width": 390, "height": 844})
    page = context.new_page()
    login(page)
    page.goto("/admin/cloud")
    expect(page.locator("#c-areas")).to_be_visible()
    assert page.evaluate(OVERFLOW) <= 1
    context.close()


@pytest.mark.parametrize("width", [390, 768, 1280])
def test_other_zone_moves_the_focus_to_the_part_of_the_world(
    browser: Browser, base_url: str, width: int
) -> None:
    context = browser.new_context(base_url=base_url, viewport={"width": width, "height": 900})
    page = context.new_page()
    login(page)
    page.goto("/admin/options")
    open_folds(page)
    row = page.locator(ZONE)
    row.locator("select[name='value']").select_option("__other__")
    area = row.locator("select[name='area']")
    expect(area).to_be_visible()
    expect(area).to_be_focused()
    # A part of the world fills «Місто»; «—» again empties it, with no error shown.
    city = row.locator("select[name='value_city']")
    area.select_option("europe")
    expect(city.locator("option[value='Europe/Lisbon']")).to_be_attached()
    area.select_option("")
    expect(city.locator("option")).to_have_count(1)
    expect(row.locator("[data-zone-failed]")).to_be_hidden()
    context.close()
