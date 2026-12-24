"""How an athlete has been coming, on a phone: one tap changes the view in place, the
address of a view opens as a page of its own, nothing runs off the narrow screen."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.test_attendance import _api
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e


def _fits(page: Page, where: str) -> None:
    wide = page.evaluate(
        "document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert wide <= 0, where


def test_the_picture_changes_with_a_tap(page: Page, browser: Browser, base_url: str) -> None:
    login(page)
    token = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    page.request.post(
        "/admin/member-clubs",
        form={"name": "Картинний", "color": "blue", "sort_order": "1", "csrf_token": token},
        max_redirects=0,
    )
    clubs = page.request.get("/api/v1/member-clubs").json()
    club_id = next(c["id"] for c in clubs if c["name"] == "Картинний")
    body: dict[str, object] = {
        "last_name": "Картинний",
        "first_name": "Приклад",
        "birth_date": "1999-09-09",
        "member_club": club_id,
    }
    who = str(_api(page, "POST", "/api/v1/athletes", body)["id"])
    page.goto(f"/attendance?club={club_id}")
    page.locator(f"#m-present-{who}").click()
    expect(page.locator(f"#a-{who}")).to_have_attribute("data-status", "present")

    context = browser.new_context(
        base_url=base_url,
        viewport={"width": 360, "height": 740},
        is_mobile=True,
        has_touch=True,
        color_scheme="dark",
        storage_state=page.context.storage_state(),
    )
    try:
        phone = context.new_page()
        errors: list[str] = []
        phone.on("pageerror", lambda e: errors.append(str(e)))
        phone.goto(f"/athletes/{who}?tab=training")
        address = phone.url
        phone.locator("#attendance > summary").tap()  # only the first block is open on a phone
        shown = phone.locator("[data-attendance-picture]")
        expect(shown.locator("[data-attendance-chart=week]")).to_be_visible()
        expect(shown.locator("[data-attendance-head]")).to_contain_text("100%")
        _fits(phone, "chart")

        phone.locator("#att-view-calendar").tap()
        expect(shown).to_have_attribute("data-attendance-picture", "calendar")
        expect(shown.locator("[data-attendance-day][data-status=present]")).to_have_count(1)
        _fits(phone, "calendar")
        # The period changes and the view stays; the profile is not left.
        phone.locator("#att-period-dates").tap()
        expect(shown.locator("[data-attendance-dates]")).to_be_visible()
        expect(shown).to_have_attribute("data-attendance-picture", "calendar")
        _fits(phone, "own dates")
        phone.locator("#att-from").fill("2020-01-01")
        phone.locator("#att-to").fill("2020-02-01")
        phone.locator("#att-show").tap()
        expect(shown.locator("[data-attendance-day]")).to_have_count(0)
        phone.locator("#att-period-year").tap()
        expect(phone.locator("#att-period-year")).to_have_attribute("aria-current", "true")
        phone.locator("#att-view-numbers").tap()
        expect(shown.locator("[data-attendance-numbers]")).to_be_visible()
        _fits(phone, "numbers")
        assert phone.url == address
        # Two taps before the first answer: the last one wins.
        phone.evaluate(
            "['calendar', 'chart'].forEach(v => document.getElementById('att-view-' + v).click())"
        )
        expect(shown).to_have_attribute("data-attendance-picture", "chart")

        # Without scripts the same switches lead to a whole page.
        phone.goto(str(phone.locator("#att-view-calendar").get_attribute("href")))
        expect(phone.locator("h1")).to_contain_text("Картинний")
        expect(shown).to_have_attribute("data-attendance-picture", "calendar")
        _fits(phone, "page")
        assert errors == []
    finally:
        context.close()
