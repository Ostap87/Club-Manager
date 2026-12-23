"""Club options in a browser: on a phone the time zone is chosen from the list, saved
with its button and reset with one more; the focus stays on the option."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, expect

from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

PHONE = {"width": 390, "height": 844}
OVERFLOW = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
ZONE = "[data-option='core.timezone']"


def test_the_time_zone_is_chosen_and_reset_on_a_phone(browser: Browser, base_url: str) -> None:
    context = browser.new_context(
        base_url=base_url, viewport=PHONE, is_mobile=True, has_touch=True, locale="uk-UA"
    )
    page = context.new_page()
    login(page)
    page.goto("/admin/options#option-core-timezone")
    row = page.locator(ZONE)
    expect(row.get_by_text("Часовий пояс клубу")).to_be_visible()
    expect(row.locator("[data-option-default]")).to_be_visible()
    assert page.evaluate(OVERFLOW) <= 1  # one column, nothing to scroll sideways
    usual = row.locator("select[name='value']").input_value()
    other = "Europe/Lisbon" if usual != "Europe/Lisbon" else "Europe/Warsaw"
    try:
        # Going through the list stores nothing: the choice is saved with the button.
        row.locator("select[name='value']").select_option(other)
        expect(row.locator("[data-option-default]")).to_be_visible()
        row.locator("[data-option-save]").tap()
        # Only this option is redrawn, and its control has the focus again.
        expect(row.locator("[data-option-reset]")).to_be_visible()
        expect(row.locator("[data-option-default]")).to_have_count(0)
        expect(row.locator("select[name='value']")).to_be_focused()
        assert page.evaluate(OVERFLOW) <= 1
        page.reload()
        expect(row.locator("select[name='value']")).to_have_value(other)
    finally:
        # The club is shared by the tests of the session: back to the default.
        page.goto("/admin/options#option-core-timezone")
        if page.locator(f"{ZONE} [data-option-reset]").count():
            page.locator(f"{ZONE} [data-option-reset]").tap()
    expect(row.locator("[data-option-default]")).to_be_visible()
    expect(row.locator("select[name='value']")).to_have_value(usual)
    expect(row.locator("select[name='value']")).to_be_focused()
    context.close()
