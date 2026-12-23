"""Interface styles in a browser: the club's style and the user's own are saved with
their button, the whole page loads again in the style, and the focus is on the chosen
card (``app.core.styles``)."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, expect

from tests.e2e.conftest import open_folds
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

DESKTOP = {"width": 1280, "height": 800}
ROW = "[data-option='core.ui_style']"
CHECKED_FOCUSED = (
    "document.activeElement && document.activeElement.matches('input[type=radio]:checked')"
    " ? document.activeElement.value : null"
)


def test_the_club_style_is_saved_and_focused(browser: Browser, base_url: str) -> None:
    context = browser.new_context(base_url=base_url, viewport=DESKTOP, locale="uk-UA")
    page = context.new_page()
    login(page)
    page.goto("/admin/options")
    open_folds(page)
    row = page.locator(ROW)
    expect(row.locator("input[value='classic']")).to_be_checked()
    # A card is wide enough for its description, whatever the window.
    assert row.locator(".style-option").first.bounding_box()["width"] >= 250  # type: ignore[index]
    try:
        with page.expect_navigation():
            row.locator("[data-option-save]").click()
        expect(page.locator("html")).to_have_attribute("data-style", "classic")
        expect(page.locator(f"{ROW} input[value='classic']")).to_be_focused()
        assert page.evaluate(CHECKED_FOCUSED) == "classic"
    finally:
        # The club is shared by the tests of the session: back to the default.
        page.goto("/admin/options")
        open_folds(page)
        if page.locator(f"{ROW} [data-option-reset]").count():
            with page.expect_navigation():
                page.locator(f"{ROW} [data-option-reset]").click()
    expect(page.locator(f"{ROW} [data-option-default]")).to_be_visible()
    context.close()


def test_the_own_style_is_saved_and_focused(browser: Browser, base_url: str) -> None:
    context = browser.new_context(base_url=base_url, viewport=DESKTOP, locale="uk-UA")
    page = context.new_page()
    login(page)
    page.goto("/account/settings")
    form = page.locator("form#style")
    expect(form.locator("input[value='club']")).to_be_checked()
    with page.expect_navigation():
        form.locator("[data-style-save]").click()
    expect(page.locator("html")).to_have_attribute("data-style", "classic")
    expect(page.locator("form#style input[value='club']")).to_be_focused()
    assert page.evaluate(CHECKED_FOCUSED) == "club"
    context.close()
