"""A very long name does not widen the page on a phone, and a message does not cover the
actions on the chosen athletes on a wide screen."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.conftest import SERVER_ZONE
from tests.e2e.test_bulk_actions import _clear, _fits
from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e

LONG = "Надзвичайнодовгопрізвищенко-Перевіряльницька"


@pytest.mark.parametrize("width", [360, 390])
def test_a_long_surname_fits_a_phone(browser: Browser, base_url: str, width: int) -> None:
    context = browser.new_context(
        base_url=base_url,
        viewport={"width": width, "height": 800},
        has_touch=True,
        is_mobile=True,
        timezone_id=SERVER_ZONE,
    )
    page = context.new_page()
    login(page)
    profile = create_athlete(page, LONG, f"Олександра{width}", "1996-06-06")
    athlete = profile.rsplit("/", 1)[1]
    name = page.locator("#profile-name")
    expect(name).to_contain_text(LONG)
    box = name.bounding_box()
    assert box and box["x"] + box["width"] <= width
    wide: list[str] = []

    def look() -> None:
        """Every page that is too wide is named, not only the first."""
        try:
            _fits(page)
        except AssertionError as error:
            wide.append(str(error))

    look()
    _clear(page)
    for address in (
        f"/athletes?view=grid&q={LONG}",
        f"/athletes?view=table&q={LONG}",
        f"/athletes/{athlete}/edit",
        f"/athletes/{athlete}/progress",
        f"/messages/{athlete}",
        "/athletes",
        "/",
    ):
        answer = page.goto(address)
        assert answer and answer.ok, address
        look()
    page.goto(f"/athletes?view=grid&q={LONG}")
    page.locator(".athlete-pick-box").first.click()
    expect(page.locator("[data-bulk-bar]")).to_be_visible()
    for address in ("/athletes/csv", "/athletes/bulk/status"):
        page.goto(address)
        look()
    assert not wide, "\n".join(wide)
    _clear(page)
    context.close()


def test_a_message_stands_above_the_actions(page: Page) -> None:
    login(page)
    create_athlete(page, "Сповіщенко", "Вгорі", "1994-04-04")
    _clear(page)
    page.goto("/athletes?view=table&q=Сповіщенко")
    page.locator("[data-select-athlete]").first.check()
    bar = page.locator("[data-bulk-bar]")
    expect(bar).to_be_visible()
    page.evaluate(
        "window.dispatchEvent(new CustomEvent('app:toast',"
        " {detail: {level: 'error', message: 'Перевірка'}}))"
    )
    toast = page.locator(".toast")
    expect(toast).to_be_visible()
    above, below = toast.bounding_box(), bar.bounding_box()
    assert above and below and above["y"] + above["height"] <= below["y"]
    _clear(page)
