"""«Як з вами зручно зв'язатися?»: the buttons give 1, 2, 3 and move up, by touch and by the
keyboard; without scripts the three selects do the same."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e


def _numbers(page: Page) -> dict[str, str]:
    found: dict[str, str] = page.eval_on_selector_all(
        "[data-way-pick]",
        "bs => Object.fromEntries(bs.filter(b => b.getAttribute('aria-pressed') === 'true')"
        ".map(b => [b.dataset.wayPick, b.querySelector('[data-way-n]').textContent]))",
    )
    return found


def test_the_order_is_tapped(page: Page) -> None:
    page.set_viewport_size({"width": 320, "height": 700})
    login(page)
    page.goto("/me")
    box = page.locator("[data-ways-field]")
    expect(box.locator("select").first).to_be_hidden()
    page.fill("#phone", "")
    page.fill("#public_email", "")
    # Without a number there is only the program itself.
    assert box.locator("[data-way-pick]:visible").count() == 1
    page.fill("#phone", "+380 67 111 22 33")
    page.fill("#public_email", "someone@example.test")
    assert box.locator("[data-way-pick]:visible").count() == 6
    for way in ("viber", "phone", "email"):
        box.locator(f"[data-way-pick={way}]").click()
    assert _numbers(page) == {"viber": "1", "phone": "2", "email": "3"}
    # A fourth one is refused and said; a second tap takes one off, the rest move up.
    box.locator("[data-way-pick=whatsapp]").click()
    expect(box.locator("[data-ways-live]")).to_contain_text("три способи")
    box.locator("[data-way-pick=viber]").click()
    assert _numbers(page) == {"phone": "1", "email": "2"}
    # The keyboard, and what a screen reader is told.
    telegram = box.locator("[data-way-pick=telegram]")
    telegram.focus()
    page.keyboard.press("Space")
    expect(telegram).to_have_attribute("aria-pressed", "true")
    expect(box.locator("[data-ways-live]")).to_have_text("Telegram: 3")
    # The address goes: its way goes, and it is back with the address.
    page.fill("#public_email", "")
    assert _numbers(page) == {"phone": "1", "telegram": "2"}
    page.fill("#public_email", "someone@example.test")
    assert _numbers(page) == {"phone": "1", "email": "2", "telegram": "3"}
    wide = page.evaluate(
        "document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert wide <= 0
    page.locator("form[action='/me'] button[type=submit]").last.click()
    page.wait_for_load_state("networkidle")
    me = page.request.get("/api/v1/profiles/me").json()
    assert me["contact_ways"] == ["phone", "email", "telegram"]
    assert _numbers(page) == {"phone": "1", "email": "2", "telegram": "3"}


def test_the_question_without_scripts(browser: Browser, page: Page, base_url: str) -> None:
    login(page)
    context = browser.new_context(
        base_url=base_url, java_script_enabled=False, storage_state=page.context.storage_state()
    )
    try:
        plain = context.new_page()
        plain.goto("/me")
        box = plain.locator("[data-ways-field]")
        expect(box.locator("[data-ways-buttons]")).to_be_hidden()
        plain.fill("#phone", "+380 67 111 22 33")
        for n, way in ((1, "whatsapp"), (2, ""), (3, "phone")):
            box.locator(f"[name=contact_way_{n}]").select_option(way)
        plain.locator("form[action='/me'] button[type=submit]").last.click()
        plain.goto("/me")
        assert box.locator("[name=contact_way_1]").input_value() == "whatsapp"
        assert box.locator("[name=contact_way_2]").input_value() == "phone"
    finally:
        context.close()
