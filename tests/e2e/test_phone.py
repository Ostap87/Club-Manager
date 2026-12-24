"""The application on a phone: the bar under the thumb, the folded filters, the worker
that keeps the interface on the device and answers when the server cannot be reached."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Browser, expect

from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

PHONE = {"width": 390, "height": 844}
OVERFLOW = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
WORKER = "navigator.serviceWorker.ready.then((r) => r.active.state)"
# What a browser sends when it can install; the user refuses its dialog.
OFFER = """() => {
  const e = new Event('beforeinstallprompt', { cancelable: true });
  e.prompt = () => Promise.resolve();
  e.userChoice = Promise.resolve({ outcome: 'dismissed' });
  window.dispatchEvent(e);
}"""
PART = (
    "fetch('/static/js/app.js?v=part', { headers: { Range: 'bytes=0-9' } }).then((r) => r.status)"
)
KEPT = (
    "caches.open('scm-static-v1').then((c) => c.keys())"
    ".then((keys) => keys.map((r) => new URL(r.url).pathname))"
)


def test_phone_navigation_and_offline_page(browser: Browser, base_url: str) -> None:
    context = browser.new_context(
        base_url=base_url, viewport=PHONE, is_mobile=True, has_touch=True, locale="uk-UA"
    )
    page = context.new_page()
    login(page)

    # The bar: the first entries of the menu and the menu itself; the top bar has no
    # second menu button.
    bar = page.locator("[data-bottom-nav]")
    expect(bar).to_be_visible()
    expect(bar.locator("a[aria-current=page]")).to_have_attribute("href", "/")
    expect(page.locator("header [data-guide=menu]")).not_to_be_visible()
    bar.locator("a[href='/athletes']").tap()
    expect(page).to_have_url(f"{base_url}/athletes")
    expect(bar.locator("a[aria-current=page]")).to_have_attribute("href", "/athletes")

    # The list comes first: filters open as a sheet on a tap. The button says how many
    # filters are on, without a reload; a chip above the list says which.
    filters = page.locator("[data-filter-panel]")
    count = page.locator("#filter-count-all")
    more = filters.locator("[data-filter-section]").first
    expect(more).not_to_be_visible()
    expect(count).not_to_be_visible()
    page.locator("[data-filter-toggle]").tap()
    expect(filters).to_have_class(re.compile(r"\bis-open\b"))
    filters.locator("label.pill:has(input[name=status][value=active])").tap()
    expect(page).to_have_url(re.compile(r"/athletes\?.*status=active"))
    filters.locator(".filter-sheet-foot [data-filter-close]").tap()
    expect(filters).not_to_have_class(re.compile(r"\bis-open\b"))
    expect(count).to_contain_text("1")
    expect(page.locator("[data-filter-chips] [data-filter-remove]")).to_have_count(1)
    expect(page.locator(".filter-chips-row [data-filter-reset]")).to_be_visible()
    # Export stays on the desktop, also after the list was swapped.
    expect(page.locator("#export-link")).not_to_be_visible()
    assert page.evaluate(OVERFLOW) <= 1
    # No copy of the page is left in the browser's storage.
    assert page.evaluate("localStorage.getItem('htmx-history-cache')") is None

    # The rest of the menu is one tap away, and closes on a choice.
    page.locator("[data-bottom-menu]").tap()
    menu = page.locator("aside.sidebar")
    expect(menu).to_be_in_viewport()
    menu.locator("details[data-nav-group=competitions] summary").tap()
    menu.locator("a[href='/tournaments']").tap()
    expect(page).to_have_url(f"{base_url}/tournaments")
    assert page.evaluate(OVERFLOW) <= 1

    # The install offer waits for the browser to allow it: nothing is shown before.
    card = page.locator("[data-install]")
    expect(card).not_to_be_visible()
    # The browser offers (a stand-in for its event, which refuses the dialog): the card
    # opens by itself, and a refusal is remembered, also on the next page.
    page.evaluate(OFFER)
    expect(card.locator("[data-install-go]")).to_be_visible()
    card.locator("[data-install-go]").tap()
    expect(card).not_to_be_visible()
    page.evaluate(OFFER)
    expect(card).not_to_be_visible()
    # It stays in the user menu, and opens above the page; the menu closes.
    page.locator("[data-user-menu-open]").tap()
    user_menu = page.locator("[data-user-menu]")
    user_menu.locator("[data-install-open]").tap()
    expect(user_menu).to_be_hidden()
    expect(card.locator("[data-install-go]")).to_be_visible()
    card.locator("[data-install-close]").tap()
    expect(card).not_to_be_visible()

    # The worker keeps the interface, never a page.
    assert page.evaluate(WORKER) == "activated"
    page.reload()
    kept = page.evaluate(KEPT)
    assert "/offline" in kept and "/static/css/app.css" in kept
    assert not [p for p in kept if p != "/offline" and not p.startswith("/static/")]
    # A part of a file cannot be kept; asking for one (a version the device does not
    # have) must still be answered.
    assert page.evaluate(PART) == 206

    # No connection: the page says so in the club's language, and "again" brings the
    # wanted page back once the connection is there.
    context.set_offline(True)
    response = page.goto("/athletes")
    assert response is not None and response.status == 503
    expect(page.locator("h1")).to_contain_text("зв")
    context.set_offline(False)
    page.locator("a").tap()
    expect(page.locator("[data-filter-toggle]")).to_be_visible()
    context.close()
