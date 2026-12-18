"""The side menu by keyboard: below 1024 px a closed drawer cannot take the focus, an open
one takes it and gives it back; from 1024 px the menu is always reachable. In every
interface style, light and dark (static/js/menu.js "sideNav", static/src/app.css .sidebar)."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, Locator, Page, expect

from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

PHONE = {"width": 390, "height": 800}
TABLET = {"width": 820, "height": 1000}
DESKTOP = {"width": 1280, "height": 800}
STYLES = ("classic", "minimal", "business", "contrast")
# Whether the focused element is inside the side menu.
IN_MENU = "!!(document.activeElement && document.activeElement.closest('aside.sidebar'))"


def _look(page: Page, style: str, dark: bool) -> None:
    page.evaluate(
        "([s, d]) => { const h = document.documentElement; h.dataset.style = s;"
        " h.classList.toggle('dark', d); }",
        [style, dark],
    )


def _inert(target: Locator) -> bool:
    return bool(target.evaluate("el => el.hasAttribute('inert')"))


def _tab_through(page: Page, presses: int = 60) -> bool:
    """Tab through the page; True when the focus ever lands in the side menu."""
    page.locator("body").focus()
    for _ in range(presses):
        page.keyboard.press("Tab")
        if page.evaluate(IN_MENU):
            return True
    return False


def test_closed_drawer_is_out_of_the_tab_order(browser: Browser, base_url: str) -> None:
    context = browser.new_context(base_url=base_url, viewport=TABLET, locale="uk-UA")
    page = context.new_page()
    login(page)
    page.goto("/athletes")
    menu = page.locator("aside.sidebar")
    opener = page.locator("header [data-guide=menu]")
    for style in STYLES:
        for dark in (False, True):
            _look(page, style, dark)
            # Closed: hidden, inert, and Tab never reaches a link of it.
            expect(menu).to_be_hidden()
            assert _inert(menu)
            assert not _tab_through(page), (style, dark)
            # Open: the focus goes to its close button; Escape closes and gives it back.
            opener.click()
            expect(menu).to_be_visible()
            assert not _inert(menu)
            expect(menu.locator("[data-nav-close]")).to_be_focused()
            assert _inert(page.locator("main"))
            page.keyboard.press("Tab")
            assert page.evaluate(IN_MENU), (style, dark)
            page.keyboard.press("Escape")
            expect(menu).to_be_hidden()
            expect(opener).to_be_focused()
            assert not _inert(page.locator("main"))
    # The close button and the scrim close it too, back on the opener.
    opener.click()
    menu.locator("[data-nav-close]").click()
    expect(menu).to_be_hidden()
    expect(opener).to_be_focused()
    opener.click()
    expect(page.locator("[x-show=navOpen]")).to_be_visible()
    page.mouse.click(TABLET["width"] - 20, TABLET["height"] // 2)
    expect(menu).to_be_hidden()
    # Wide again: the menu is on the screen and reachable, nothing behind it is inert.
    opener.click()
    page.set_viewport_size(DESKTOP)
    expect(menu).to_be_visible()
    page.wait_for_function(
        "!document.querySelector('main').hasAttribute('inert')"
        " && !document.querySelector('aside.sidebar').hasAttribute('inert')"
    )
    context.close()


def test_wide_menu_is_reachable(browser: Browser, base_url: str) -> None:
    context = browser.new_context(base_url=base_url, viewport=DESKTOP, locale="uk-UA")
    page = context.new_page()
    login(page)
    page.goto("/athletes")
    menu = page.locator("aside.sidebar")
    for style in STYLES:
        for dark in (False, True):
            _look(page, style, dark)
            expect(menu).to_be_visible()
            assert not _inert(menu)
            assert _tab_through(page), (style, dark)
    context.close()


def test_open_drawer_holds_the_page(browser: Browser, base_url: str) -> None:
    """Open, the drawer is a labelled modal dialog: the skip link is out of reach, the page
    behind does not scroll, a toast above it cannot take the focus, and a resize keeps the
    focus on the screen."""
    context = browser.new_context(base_url=base_url, viewport=PHONE, locale="uk-UA")
    page = context.new_page()
    login(page)
    page.goto("/athletes")
    menu = page.locator("aside.sidebar")
    opener = page.locator("[data-bottom-nav] button[aria-controls=sidebar]")
    expect(opener).to_have_attribute("aria-haspopup", "dialog")
    assert menu.get_attribute("aria-label") is None
    page.evaluate(
        "window.dispatchEvent(new CustomEvent('app:toast',"
        " {detail: {level: 'error', message: 'Toast'}}))"
    )
    toast_close = page.locator("[data-toasts] .toast-close")
    expect(toast_close).to_be_visible()
    opener.click()
    expect(menu).to_be_visible()
    expect(menu).to_have_attribute("aria-modal", "true")
    assert menu.get_attribute("aria-label")
    assert _inert(page.locator(".skip-link"))
    assert _inert(page.locator("[data-toasts]"))
    for _ in range(40):
        page.keyboard.press("Tab")
        assert page.evaluate(
            "!document.activeElement.closest("
            "'.skip-link, [data-toasts], main, header, [data-bottom-nav]')"
        )
    expect(toast_close).to_be_visible()
    page.mouse.move(PHONE["width"] - 10, PHONE["height"] // 2)
    page.mouse.wheel(0, 2000)
    page.wait_for_timeout(200)
    assert page.evaluate("window.scrollY") == 0
    # Wide with the menu open: the focus stays in the menu; narrow again it goes to the opener.
    page.set_viewport_size(DESKTOP)
    page.wait_for_function(IN_MENU)
    # The resize handler releases the page asynchronously; the focus is already in the menu.
    page.wait_for_function(
        "!document.querySelector('.skip-link').hasAttribute('inert')"
        " && !document.querySelector('[data-toasts]').hasAttribute('inert')"
    )
    assert page.evaluate(IN_MENU)
    page.set_viewport_size(PHONE)
    expect(opener).to_be_focused()
    context.close()


def test_drawer_without_javascript(browser: Browser, base_url: str) -> None:
    context = browser.new_context(base_url=base_url, viewport=PHONE, locale="uk-UA")
    login(context.new_page())
    page = browser.new_context(
        base_url=base_url,
        viewport=PHONE,
        locale="uk-UA",
        java_script_enabled=False,
        storage_state=context.storage_state(),
    ).new_page()
    page.goto("/athletes")
    menu = page.locator("aside.sidebar")
    expect(menu).to_be_hidden()
    page.locator("[data-bottom-nav] a[href='#sidebar']").click()
    expect(menu).to_be_visible()
    menu.locator("a[href='#']").click()
    expect(menu).to_be_hidden()
    page.context.close()
    context.close()
