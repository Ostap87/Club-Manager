"""A very long name does not widen the page on a phone, and a message does not cover the
actions on the chosen athletes on a wide screen."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, Locator, Page, expect

from tests.e2e.conftest import SERVER_ZONE
from tests.e2e.test_bulk_actions import _clear, _fits
from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e

LONG = "Надзвичайнодовгопрізвищенко-Перевіряльницька"
SOLID = "Надзвичайнодовгопрізвищенкоперевіряльницька"  # nowhere to break it
STYLES = ("classic", "minimal", "business", "contrast")


@pytest.mark.parametrize(("width", "surname"), [(360, SOLID), (390, LONG)])
def test_a_long_surname_fits_a_phone(
    browser: Browser, base_url: str, width: int, surname: str
) -> None:
    context = browser.new_context(
        base_url=base_url,
        viewport={"width": width, "height": 800},
        has_touch=True,
        is_mobile=True,
        timezone_id=SERVER_ZONE,
    )
    page = context.new_page()
    login(page)
    profile = create_athlete(page, surname, f"Олександра{width}", "1996-06-06")
    athlete = profile.rsplit("/", 1)[1]
    name = page.locator("#profile-name")
    expect(name).to_contain_text(surname)
    box = name.bounding_box()
    assert box and box["x"] + box["width"] <= width
    wide: list[str] = []

    def look() -> None:
        """In every style; each page that is too wide is named, not only the first."""
        for style in STYLES:
            page.evaluate("name => { document.documentElement.dataset.style = name }", style)
            try:
                _fits(page)
            except AssertionError as error:
                wide.append(f"{style}: {error}")

    look()
    _clear(page)
    for address in (
        f"/athletes?view=grid&q={surname}",
        f"/athletes?view=table&q={surname}",
        f"/athletes/{athlete}/edit",
        f"/athletes/{athlete}/progress",
        f"/messages/{athlete}",
        "/athletes",
        "/",
    ):
        answer = page.goto(address)
        assert answer and answer.ok, address
        look()
    page.goto(f"/athletes?view=grid&q={surname}")
    page.locator(".athlete-pick-box").first.click()
    expect(page.locator("[data-bulk-bar]")).to_be_visible()
    for address in ("/athletes/csv", "/athletes/bulk/status"):
        page.goto(address)
        look()
    assert not wide, "\n".join(wide)
    _clear(page)
    context.close()


def _apart(toast: Locator, bar: Locator) -> None:
    """The message covers nothing of the bar: it is above it, or below it where it fits."""
    one, two = toast.bounding_box(), bar.bounding_box()
    assert one and two
    assert one["y"] + one["height"] <= two["y"] or two["y"] + two["height"] <= one["y"], (one, two)


def test_a_message_never_covers_the_actions(page: Page) -> None:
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
    _apart(toast, bar)
    # The page grows while the message is shown: it follows the bar.
    page.get_by_text("Більше фільтрів").first.click()
    page.wait_for_timeout(500)
    expect(toast).to_be_visible()
    _apart(toast, bar)
    _clear(page)
