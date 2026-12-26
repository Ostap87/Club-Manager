"""A parent with two children on a phone: short pages, the chosen child kept between them, the
code of that child, and the payment details copied with a tap."""

from __future__ import annotations

from datetime import date

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.conftest import server_day
from tests.e2e.test_attendance import _api
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

PASSWORD = "Cabinet-Pages-Pass-2026"
IBAN = "UA143052990000012345678901234"  # made up, with the right check digits
PAGES = ("", "/training", "/payment", "/documents", "/results", "/profile")


def _fits(page: Page, where: str) -> None:
    wide = page.evaluate(
        "document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert wide <= 0, where


def test_two_children_on_a_phone(page: Page, browser: Browser, base_url: str) -> None:
    login(page)
    born = date(server_day().year - 10, 3, 3).isoformat()
    kids = []
    for last in ("Кабінетна", "Кабінетний"):
        card: dict[str, object] = {
            "last_name": last,
            "first_name": "Дитина",
            "birth_date": born,
            "phone": "+380501112233",
            "emergency_name": "Мама Приклад",
            "emergency_phone": "+380671112233",
        }
        kids.append(str(_api(page, "POST", "/api/v1/athletes?confirm_duplicate=true", card)["id"]))
    _api(
        page,
        "PUT",
        "/api/v1/membership/payment-details",
        {"recipient": "Отримувач Приклад", "iban": IBAN, "note": "Або готівкою на рецепції"},
    )
    invite = _api(
        page,
        "POST",
        f"/api/v1/athletes/{kids[0]}/account/invitations",
        {"relation": "parent", "display_name": "Мама"},
    )
    context = browser.new_context(
        base_url=base_url,
        viewport={"width": 390, "height": 844},
        is_mobile=True,
        has_touch=True,
        permissions=["clipboard-read", "clipboard-write"],
    )
    try:
        phone = context.new_page()
        errors: list[str] = []
        phone.on("pageerror", lambda e: errors.append(str(e)))
        phone.goto(str(invite["url"]))
        phone.fill("[name=display_name]", "Мама")
        phone.fill("[name=username]", "e2e.two.children")
        phone.fill("[name=password]", PASSWORD)
        phone.fill("[name=password2]", PASSWORD)
        phone.locator("form button[type=submit]").first.click()
        phone.wait_for_load_state("networkidle")
        user = phone.request.get("/api/v1/auth/me").json()["id"]
        _api(
            page,
            "POST",
            f"/api/v1/athletes/{kids[1]}/account/links",
            {"user_id": user, "relation": "parent"},
        )

        # The first page is short, and every page fits the narrowest phone.
        phone.goto("/my")
        tall = phone.evaluate("document.documentElement.scrollHeight / innerHeight")
        assert tall <= 1.5, tall
        for width, height in ((390, 844), (320, 568)):
            phone.set_viewport_size({"width": width, "height": height})
            for name in PAGES:
                phone.goto(f"/my{name}")
                _fits(phone, f"{name} at {width}")
                # The chapter about the page, under the thumb and not only in a menu.
                about = phone.locator("[data-cabinet-help]")
                expect(about).to_be_visible()
                box = about.bounding_box()
                assert box and box["height"] >= 44, name
        phone.set_viewport_size({"width": 390, "height": 844})

        # The child chosen on one page is the child of the next ones and of the code.
        phone.goto("/my")
        chosen = phone.locator("[data-portal-switch] [aria-current=page]")
        expect(chosen).to_contain_text("Кабінетна")
        phone.locator(f'[data-portal-switch] a[href*="{kids[1]}"]').tap()
        expect(chosen).to_contain_text("Кабінетний")
        phone.locator("[data-bottom-nav] a[href='/my/payment']").tap()
        phone.wait_for_url("**/my/payment*")
        expect(chosen).to_contain_text("Кабінетний")
        phone.goto("/my/messages")
        phone.locator(".topbar [data-entry-code-open]").tap()
        dialog = phone.locator("dialog[data-entry-code]")
        expect(dialog).to_be_visible()
        expect(dialog.locator(f'[data-entry-code-pane="{kids[1]}"]')).to_be_visible()
        expect(dialog.locator(f'[data-entry-code-pane="{kids[0]}"]')).to_be_hidden()
        dialog.locator("[data-entry-code-close]").last.tap()

        # A tap copies the account without the spaces it is shown with.
        phone.goto("/my/payment")
        phone.locator(f'[data-copy="{IBAN}"]').tap()
        assert phone.evaluate("navigator.clipboard.readText()") == IBAN

        # A link of an old notification finds the page where its place is now.
        phone.goto("/my#change-1")
        phone.wait_for_url("**/my/training*#change-1")
        assert errors == []
    finally:
        context.close()
