"""The settings navigation at three widths (docs/development/design/settings.md 2.5-2.7):
from 768 px two rows of links that never wrap, the current item in view; under 768 px one
44 px select that opens the chosen page, the content close below it; the skip link."""

from __future__ import annotations

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.conftest import fits_width
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

PHONE = {"width": 390, "height": 800}
TABLET = {"width": 820, "height": 1000}
DESKTOP = {"width": 1280, "height": 800}
PAGES = ("/admin/users", "/admin/trash", "/admin/backups", "/admin/options")


def _open(browser: Browser, base_url: str, viewport: dict[str, int]) -> Page:
    context = browser.new_context(base_url=base_url, viewport=viewport, locale="uk-UA")
    page = context.new_page()
    login(page)
    return page


def _single_line(page: Page, selector: str) -> None:
    """Every link of the row sits on one line and none is taller than the row."""
    tops = page.locator(f"{selector} > a").evaluate_all(
        "els => els.map(e => Math.round(e.getBoundingClientRect().top))"
    )
    assert tops and len(set(tops)) == 1, (selector, tops)
    overflow = page.locator(selector).evaluate("el => getComputedStyle(el).flexWrap")
    assert overflow == "nowrap"


@pytest.mark.parametrize("viewport", [TABLET, DESKTOP], ids=["820", "1280"])
def test_rows_never_wrap_and_show_the_current_page(
    browser: Browser, base_url: str, viewport: dict[str, int]
) -> None:
    page = _open(browser, base_url, viewport)
    for path in PAGES:
        page.goto(path)
        expect(page.locator("[data-settings-select]")).to_be_hidden()
        _single_line(page, "[data-admin-groups]")
        _single_line(page, "[data-admin-tabs]")
        for sel in ("[data-admin-groups] [aria-current]", "[data-admin-tabs] [aria-current]"):
            item = page.locator(sel)
            expect(item).to_be_visible()
            inside = item.evaluate(
                "el => { const r = el.getBoundingClientRect();"
                " const b = el.parentElement.getBoundingClientRect();"
                " return r.left >= b.left - 1 && r.right <= b.right + 1; }"
            )
            assert inside, (path, sel)
        # The heading names the page the row marks.
        h1 = page.locator("h1").first
        expect(h1).to_be_visible()
        expect(h1).to_have_text(
            page.locator("[data-admin-tabs] [aria-current]").inner_text().strip()
        )
        # No sideways scroll of the page itself.
        fits_width(page)
    page.context.close()


@pytest.mark.parametrize("width", [800, 1024])
def test_the_current_page_is_clear_of_the_fade(browser: Browser, base_url: str, width: int) -> None:
    page = _open(browser, base_url, {"width": width, "height": 900})
    for path in ("/admin/weight-categories", "/admin/exchange", "/admin/trash"):
        page.goto(path)
        page.wait_for_load_state("load")
        for sel in ("[data-admin-groups]", "[data-admin-tabs]"):
            row = page.locator(sel)
            gap = row.evaluate(
                "row => { const el = row.querySelector('[aria-current]');"
                " const r = el.getBoundingClientRect(), b = row.getBoundingClientRect();"
                " const max = row.scrollWidth - row.clientWidth;"
                " const cutL = row.scrollLeft > 1, cutR = row.scrollLeft < max - 1;"
                " return [r.left - b.left - (cutL ? 24 : 0),"
                " b.right - r.right - (cutR ? 24 : 0)]; }"
            )
            assert min(gap) >= -0.5, (width, path, sel, gap)
    page.context.close()


def test_phone_has_one_select_that_opens_the_page(browser: Browser, base_url: str) -> None:
    page = _open(browser, base_url, PHONE)
    page.goto("/admin/users")
    select = page.locator("[data-settings-select]")
    expect(select).to_be_visible()
    expect(page.locator("[data-admin-groups]")).to_be_hidden()
    expect(page.locator("[data-admin-tabs]")).to_be_hidden()
    box = select.bounding_box()
    assert box and box["height"] >= 44
    # From the top of the breadcrumb to the bottom of the select: at most 80 px.
    crumb = page.locator("[data-settings-head] .breadcrumb").bounding_box()
    assert crumb
    assert box["y"] + box["height"] - crumb["y"] <= 80
    # The page's name is the select's: the heading is for screen readers only.
    assert page.locator("h1.page-title").evaluate("el => el.getBoundingClientRect().width") <= 1
    fits_width(page)
    select.select_option("trash")
    page.wait_for_url("**/admin/trash")
    expect(page.locator("[data-settings-select]")).to_have_value("trash")
    # Back: the select names the page shown again, not the one just left.
    page.go_back()
    page.wait_for_url("**/admin/users")
    expect(page.locator("[data-settings-select]")).to_have_value("users")
    page.context.close()


def test_without_scripts_the_go_button_opens_the_page(browser: Browser, base_url: str) -> None:
    context = browser.new_context(
        base_url=base_url, viewport=PHONE, locale="uk-UA", java_script_enabled=False
    )
    page = context.new_page()
    login(page)
    page.goto("/admin/users")
    button = page.locator(".settings-select button[type=submit]")
    box = button.bounding_box()
    assert box and box["height"] >= 44
    page.locator("[data-settings-select]").select_option("trash")
    button.click()
    page.wait_for_url("**/admin/trash")
    context.close()


@pytest.mark.parametrize("viewport", [PHONE, TABLET, DESKTOP], ids=["390", "820", "1280"])
def test_home_page_cards(browser: Browser, base_url: str, viewport: dict[str, int]) -> None:
    page = _open(browser, base_url, viewport)
    page.goto("/admin")
    expect(page.locator("[data-settings-section]").first).to_be_visible()
    expect(page.locator("[data-admin-groups]")).to_have_count(0)
    rows = page.locator("[data-settings-page]")
    # The rare ones are folded: opened, they are as tall as the others.
    page.evaluate("document.querySelectorAll('details.fold-item').forEach(d => { d.open = true })")
    heights = rows.evaluate_all("els => els.map(e => e.getBoundingClientRect().height)")
    floor = 56 if viewport is PHONE else 44
    assert heights and min(heights) >= floor - 0.5, heights
    fits_width(page)
    rows.filter(has=page.locator("text=Видалені записи")).first.click()
    page.wait_for_url("**/admin/trash")
    page.context.close()


def test_skip_link_moves_past_the_navigation(browser: Browser, base_url: str) -> None:
    page = _open(browser, base_url, DESKTOP)
    page.goto("/admin/users")
    skip = page.locator("[data-settings-skip]")
    skip.focus()
    expect(skip).to_be_visible()
    page.keyboard.press("Enter")
    assert (
        page.evaluate("document.activeElement && document.activeElement.id") == "settings-content"
    )
    page.context.close()
