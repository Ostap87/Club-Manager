"""The messengers next to a phone and "save to the phone", on the narrowest phone. The
person and the number are invented; no messenger is opened."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, expect

from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e

OVERFLOW = "document.documentElement.scrollWidth - document.documentElement.clientWidth"


def test_messengers_and_the_contact_file_on_a_phone(browser: Browser, base_url: str) -> None:
    context = browser.new_context(
        base_url=base_url,
        viewport={"width": 360, "height": 780},
        is_mobile=True,
        has_touch=True,
        locale="uk-UA",
    )
    page = context.new_page()
    login(page)
    url = create_athlete(page, "Значкович", "Петро", "1995-05-05")
    aid = url.rsplit("/", 1)[1]
    token = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    r = page.request.patch(
        f"/api/v1/athletes/{aid}",
        data={"phone": "+380671112233"},
        headers={"X-CSRF-Token": token},
    )
    assert r.ok, r.text()

    page.goto(url)
    icons = page.locator("[data-messenger]")
    expect(icons).to_have_count(3)
    # Every icon is on the screen, large enough for a finger and apart from the next one.
    right = 0.0
    for i in range(3):
        box = icons.nth(i).bounding_box()
        assert box is not None
        assert box["width"] >= 44 and box["x"] >= right and box["x"] + box["width"] <= 360
        right = box["x"] + box["width"]
    assert page.evaluate(OVERFLOW) == 0

    page.goto("/athletes?view=table&q=Значкович")
    viber = page.locator("[data-messenger=viber]:visible")
    box = viber.bounding_box()
    assert box is not None and box["x"] + box["width"] <= 360

    page.goto(url)
    page.locator("[data-save-contact]").tap()
    expect(page.locator("[data-contact-qr] svg")).to_be_visible()
    assert page.evaluate(OVERFLOW) == 0
    with page.expect_download() as download:
        page.locator("[data-contact-vcf]").tap()
    assert download.value.suggested_filename == "contact.vcf"
    text = download.value.path().read_text(encoding="utf-8")
    assert "FN:Значкович Петро" in text and "TEL;TYPE=CELL:+380671112233" in text
    context.close()
