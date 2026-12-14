"""The application on a phone: the bar under the thumb, the folded filters, the worker
that keeps the interface on the device and answers when the server cannot be reached."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, expect

from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

PHONE = {"width": 390, "height": 844}
OVERFLOW = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
WORKER = "navigator.serviceWorker.ready.then((r) => r.active.state)"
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

    # The list comes first: filters are folded and open on a tap.
    filters = page.locator("[data-filters]")
    expect(filters.locator("input[name=status]").first).not_to_be_visible()
    filters.locator("summary").tap()
    expect(filters.locator("input[name=status]").first).to_be_attached()
    expect(filters).to_have_attribute("open", "")
    assert page.evaluate(OVERFLOW) <= 1

    # The rest of the menu is one tap away, and closes on a choice.
    page.locator("[data-bottom-menu]").tap()
    menu = page.locator("aside.sidebar")
    expect(menu).to_be_in_viewport()
    menu.locator("details[data-nav-group=competitions] summary").tap()
    menu.locator("a[href='/tournaments']").tap()
    expect(page).to_have_url(f"{base_url}/tournaments")
    assert page.evaluate(OVERFLOW) <= 1

    # The install offer waits for the browser to allow it: nothing is shown before.
    expect(page.locator("[data-install]")).not_to_be_visible()

    # The worker keeps the interface, never a page.
    assert page.evaluate(WORKER) == "activated"
    page.reload()
    kept = page.evaluate(KEPT)
    assert "/offline" in kept and "/static/css/app.css" in kept
    assert not [p for p in kept if p != "/offline" and not p.startswith("/static/")]

    # No connection: the page says so in the club's language, and "again" brings the
    # wanted page back once the connection is there.
    context.set_offline(True)
    response = page.goto("/athletes")
    assert response is not None and response.status == 503
    expect(page.locator("h1")).to_contain_text("зв")
    context.set_offline(False)
    page.locator("a").tap()
    expect(page.locator("[data-filters]")).to_be_visible()
    context.close()
