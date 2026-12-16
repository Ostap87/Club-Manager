"""The user menu in the browser: the keyboard, the theme and help on a phone
(docs/development/design/shell-and-home.md, sections 2.3 and 5)."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

DARK = re.compile(r"\bdark\b")


def test_user_menu_by_keyboard(page: Page, base_url: str) -> None:
    login(page)
    page.goto("/athletes")
    trigger = page.locator("#user-menu-btn")
    menu = page.locator("#user-menu")
    expect(menu).to_be_hidden()
    trigger.focus()
    page.keyboard.press("ArrowDown")
    expect(menu).to_be_visible()
    expect(trigger).to_have_attribute("aria-expanded", "true")
    expect(page.locator("[data-user-menu-item=profile]")).to_be_focused()
    # Up from the first item wraps to the last one, sign-out.
    page.keyboard.press("ArrowUp")
    expect(page.locator("[data-user-menu-item=logout]")).to_be_focused()
    page.keyboard.press("Home")
    expect(page.locator("[data-user-menu-item=profile]")).to_be_focused()
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()
    expect(trigger).to_be_focused()
    expect(trigger).to_have_attribute("aria-expanded", "false")
    # ArrowUp opens on the last item; Tab closes and moves on.
    page.keyboard.press("ArrowUp")
    expect(page.locator("[data-user-menu-item=logout]")).to_be_focused()
    page.keyboard.press("Tab")
    expect(menu).to_be_hidden()
    # A click outside closes; Ctrl+K closes it and opens the search.
    trigger.click()
    expect(menu).to_be_visible()
    page.locator("h1").click()
    expect(menu).to_be_hidden()
    trigger.click()
    page.keyboard.press("Control+k")
    expect(menu).to_be_hidden()
    expect(page.locator("#quick-search")).to_be_visible()
    page.keyboard.press("Escape")
    # Enter opens an item.
    trigger.click()
    page.locator("[data-user-menu-item=settings]").focus()
    page.keyboard.press("Enter")
    expect(page).to_have_url(f"{base_url}/account/settings")


def test_theme_from_the_menu_is_kept_with_the_account(page: Page) -> None:
    login(page)
    page.goto("/")
    page.locator("#user-menu-btn").click()
    dark = page.locator("#user-menu [data-theme-choice=dark]")
    with page.expect_response("**/account/settings"):
        dark.click()
    # Choosing does not close the menu; the page changes at once.
    expect(page.locator("#user-menu")).to_be_visible()
    expect(page.locator("html")).to_have_class(DARK)
    expect(dark).to_have_attribute("aria-checked", "true")
    # ArrowRight moves inside the three; Enter chooses.
    page.keyboard.press("ArrowRight")
    expect(page.locator("#user-menu [data-theme-choice=auto]")).to_be_focused()
    # Another device of the same account: the saved choice comes from the server.
    page.evaluate("localStorage.clear()")
    page.goto("/account/settings")
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    expect(page.locator("input[data-theme-choice=dark]")).to_be_checked()
    with page.expect_response("**/account/settings") as saved:
        page.locator("label:has(input[data-theme-choice=light])").click()
    assert saved.value.status == 204
    expect(page.locator("html")).not_to_have_class(DARK)


def test_help_is_in_the_menu_on_a_phone(page: Page) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    login(page)
    page.goto("/athletes")
    expect(page.locator("[data-topbar-row] .topbar-inner > div > [data-help-open]")).to_be_hidden()
    page.locator("#user-menu-btn").click()
    page.locator("[data-user-menu-item=help-here]").click()
    expect(page.locator("#help-dialog")).to_be_visible()
    expect(page.locator("#user-menu")).to_be_hidden()
