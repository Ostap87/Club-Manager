"""Guided tours in a real browser: started from the help button, stepped through, closed."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e


def test_tour_from_the_help_button(page: Page) -> None:
    login(page)
    page.goto("/athletes")
    pop = page.locator("#tour-pop")
    expect(pop).to_be_hidden()  # the automatic start is off for the e2e server

    page.locator("[data-help-open]:visible").click()
    expect(page.locator("#help-dialog")).to_be_visible()
    page.locator('[data-tour-start="athletes.list"]').click()
    expect(page.locator("#help-dialog")).to_be_hidden()
    expect(pop).to_be_visible()
    expect(page.locator("#tour-ring")).to_be_visible()
    first = page.locator("#tour-title").inner_text()
    assert first
    expect(page.locator("[data-tour-back]")).to_be_hidden()

    # Forward and back change the hint; the last step ends the tour.
    page.locator("[data-tour-next]").click()
    expect(page.locator("#tour-title")).not_to_have_text(first)
    page.locator("[data-tour-back]").click()
    expect(page.locator("#tour-title")).to_have_text(first)
    for _ in range(10):
        if not pop.is_visible():
            break
        page.locator("[data-tour-next]").click()
    expect(pop).to_be_hidden()
    expect(page.locator("#tour-ring")).to_be_hidden()

    # Esc skips; the page under the tour is usable again.
    page.locator("[data-help-open]:visible").click()
    page.locator('[data-tour-start="athletes.list"]').click()
    expect(pop).to_be_visible()
    page.keyboard.press("Escape")
    expect(pop).to_be_hidden()
    page.locator('a[href="/athletes/new"]').first.click()
    expect(page).to_have_url("/athletes/new")
