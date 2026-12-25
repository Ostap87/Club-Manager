"""«Зв'язок» and «Додатково» on a phone and wider: every page of communication is in sight
as a tab, the page does not scroll sideways, the rare settings open with one tap."""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest
from playwright.sync_api import Browser, Locator, Page, expect

from tests.e2e.conftest import fits_width
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

PATHS = ("/messages", "/broadcasts", "/mail", "/telegram", "/notifications", "/helpers")


@pytest.fixture(params=[360, 768, 1280])
def screen(browser: Browser, base_url: str, request: pytest.FixtureRequest) -> Iterator[Page]:
    touch = request.param < 1024
    context = browser.new_context(
        base_url=base_url,
        viewport={"width": request.param, "height": 780},
        is_mobile=touch,
        has_touch=touch,
        locale="uk-UA",
        reduced_motion="reduce",
    )
    page = context.new_page()
    login(page)
    yield page
    context.close()


def _in_sight(page: Page, item: Locator) -> bool:
    box, size = item.bounding_box(), page.viewport_size
    assert box and size
    return box["x"] >= 0 and box["x"] + box["width"] <= size["width"]


def test_every_page_of_communication_is_a_tab_in_sight(screen: Page) -> None:
    touch = (screen.viewport_size or {})["width"] < 1024
    screen.goto("/")
    if touch:
        screen.locator("[aria-controls=sidebar]:visible").first.click()
    screen.locator("aside.sidebar nav a", has_text="Зв'язок").click()
    expect(screen).to_have_url(re.compile(r"/messages$"))
    for path in PATHS:
        screen.locator(f"[data-section-tab='{path}']").click()
        expect(screen).to_have_url(re.compile(f"{path}$"))
        current = screen.locator("[data-section-tabs] [aria-current=page]")
        expect(current).to_have_count(1)
        assert current.get_attribute("href") == path
        fits_width(screen)
        targets = screen.locator("[data-section-tabs] a, [data-section-tabs] button").all()
        assert len(targets) >= len(PATHS) + 1
        for item in targets:
            assert _in_sight(screen, item), (path, item.inner_text())
            box = item.bounding_box()
            assert box and (not touch or min(box["height"], box["width"]) >= 43.5), (path, box)


def test_further_in_the_tabs_are_one_line_with_the_current_in_view(screen: Page) -> None:
    for path, tab in (("/notifications/rules", "/notifications"), ("/helpers/new", "/helpers")):
        screen.goto(path)
        tops = screen.locator("[data-section-tab]").evaluate_all(
            "els => els.map(e => Math.round(e.getBoundingClientRect().top))"
        )
        assert len(set(tops)) == 1, (path, tops)
        assert _in_sight(screen, screen.locator(f"[data-section-tab='{tab}']"))
        fits_width(screen)


def test_a_tab_is_pinned_from_its_page(screen: Page) -> None:
    screen.goto("/mail")
    screen.locator("[data-tab-pin='/mail']").click()
    expect(screen.locator("aside.sidebar nav > .nav-row a[href='/mail']")).to_have_count(1)
    screen.locator("[data-tab-pin='/mail']").click()
    expect(screen.locator("aside.sidebar nav > .nav-row a[href='/mail']")).to_have_count(0)


def test_the_rare_settings_open_with_one_tap(screen: Page) -> None:
    screen.goto("/admin")
    page_link = screen.locator("[data-settings-page='weight_categories']")
    expect(page_link).to_be_hidden()
    fold = screen.locator("#settings-more-reference")
    expect(fold.locator("summary")).to_contain_text("Вагові категорії")
    fold.locator("summary").click()
    expect(page_link).to_be_visible()
    fits_width(screen)
    page_link.click()
    expect(screen).to_have_url(re.compile(r"/admin/weight-categories$"))


def test_the_row_leads_to_the_rare_pages(screen: Page) -> None:
    if (screen.viewport_size or {})["width"] < 768:
        pytest.skip("a phone has the list of all the pages instead of the row")
    screen.goto("/admin/membership-plans")
    screen.locator("[data-admin-more]").click()
    expect(screen.locator("[data-settings-page='weight_categories']")).to_be_visible()
