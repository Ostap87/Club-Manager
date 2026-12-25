"""The filters of a list with one thumb at 360 px and with a mouse on a wide screen: the
quick ones stand in a row, the rest is a sheet, a chip takes away one choice, the page keeps
its place and its address."""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.test_filter_sheet import OPEN, OVERFLOW
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

CONTROLS = "a, button, input, select, summary, label.pill, label.segmented-item"
SMALL = f"""(root) => [...document.querySelectorAll(root)]
  .flatMap(r => [...r.querySelectorAll(':is({CONTROLS})')])
  .filter(e => e.checkVisibility() && !e.matches('.sr-only'))
  .map(e => [e.outerHTML.slice(0, 90), e.getBoundingClientRect().height])
  .filter(([, h]) => h < 43.5)"""


@pytest.fixture
def thumb(browser: Browser, base_url: str) -> Iterator[Page]:
    context = browser.new_context(
        base_url=base_url,
        viewport={"width": 360, "height": 640},
        is_mobile=True,
        has_touch=True,
        locale="uk-UA",
    )
    page = context.new_page()
    login(page)
    yield page
    context.close()


def _child_and_adult(page: Page) -> None:
    token = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    for last, born in (("Фільтренко", "2016-04-03"), ("Фільтрович", "1990-04-03")):
        made = page.request.post(
            "/api/v1/athletes",
            data={
                "last_name": last,
                "first_name": "Мар’яна",
                "birth_date": born,
                "emergency_name": "Олена",
                "emergency_phone": "+380670000001",
            },
            headers={"X-CSRF-Token": token},
        )
        # Already there: another test of this file made them.
        assert made.status in (201, 409), made.text()


def test_filters_with_one_thumb(thumb: Page) -> None:
    page = thumb
    _child_and_adult(page)
    page.goto("/athletes")
    # A quick filter answers at once, with the sheet closed.
    panel = page.locator("[data-filter-panel]")
    quick = panel.locator("label.pill:has(input[name=status][value=active])")
    quick.scroll_into_view_if_needed()
    quick.tap()
    expect(page).to_have_url(re.compile(r"[?&]status=active"))
    expect(panel).not_to_have_class(OPEN)
    assert page.evaluate(OVERFLOW) <= 1
    assert page.evaluate(SMALL, ".filter-bar") == []

    # The search takes the name with another apostrophe and the words in any order.
    page.locator("#q").fill("мар'яна фільтр")
    expect(page.locator("#results")).to_contain_text("Фільтренко")
    expect(page.locator("#results")).to_contain_text("Фільтрович")

    # The age is in the sheet, in the first fold, which is open.
    page.locator("[data-filter-toggle]").tap()
    expect(panel).to_have_class(OPEN)
    assert page.evaluate(SMALL, "#filter-panel") == []
    panel.locator("input[name='f.years.max']").fill("17")
    panel.locator("input[name='f.years.max']").press("Tab")
    expect(page).to_have_url(re.compile(r"f\.years\.max=17"))
    expect(panel.locator("#filter-apply-count")).to_contain_text("1")
    panel.locator(".filter-sheet-foot [data-filter-close]").tap()
    expect(page.locator("#results")).not_to_contain_text("Фільтрович")
    # Only what is chosen is in the address.
    assert "f.born" not in page.url and "=&" not in page.url

    # A chip takes away its own choice; the page can be opened again as it is.
    expect(page.locator("[data-filter-remove]")).to_have_count(3)
    page.reload()
    expect(page.locator("[data-filter-remove]")).to_have_count(3)
    page.locator("[data-filter-name='f.years.min f.years.max']").tap()
    expect(page.locator("[data-filter-remove]")).to_have_count(2)
    expect(page.locator("#results")).to_contain_text("Фільтрович")
    page.locator(".filter-chips-row [data-filter-reset]").tap()
    expect(page.locator("[data-filter-remove]")).to_have_count(0)
    expect(page.locator("#q")).to_have_value("")
    assert page.evaluate(OVERFLOW) <= 1


def test_memberships_keep_the_filters_between_tabs(thumb: Page) -> None:
    page = thumb
    page.goto("/membership?tab=all")
    page.locator("[data-filter-toggle]").tap()
    panel = page.locator("[data-filter-panel]")
    panel.locator("input[name='f.years.min']").fill("18")
    panel.locator("input[name='f.years.min']").press("Tab")
    expect(page).to_have_url(re.compile(r"tab=all.*f\.years\.min=18"))
    panel.locator(".filter-sheet-foot [data-filter-close]").tap()
    assert page.evaluate(OVERFLOW) <= 1
    page.locator(".tabs a[href*='tab=active']").tap()
    expect(page).to_have_url(re.compile(r"tab=active.*f\.years\.min=18"))
    expect(page.locator("[data-filter-remove]")).to_have_count(1)
    page.locator(".filter-chips-row [data-filter-reset]").tap()
    expect(page.locator("[data-filter-remove]")).to_have_count(0)
    # The tab stays.
    expect(page).to_have_url(re.compile(r"/membership\?tab=active$"))


def test_the_change_log_with_one_thumb(thumb: Page) -> None:
    page = thumb
    _child_and_adult(page)
    page.goto("/admin/audit")
    assert page.evaluate(OVERFLOW) <= 1
    page.locator("[data-filter-toggle]").tap()
    panel = page.locator("[data-filter-panel]")
    assert page.evaluate(SMALL, "#filter-panel") == []
    panel.locator("select[name=entity_type]").select_option("section:athletes")
    expect(page).to_have_url(re.compile(r"entity_type=section%3Aathletes"))
    panel.locator(".filter-sheet-foot [data-filter-close]").tap()
    # The quick periods and the file carry what is chosen.
    today = page.locator("[data-audit-quick]").first
    expect(today).to_have_attribute("href", re.compile(r"section=athletes"))
    expect(page.locator("[data-audit-export]")).to_have_attribute(
        "href", re.compile(r"section=athletes")
    )
    today.tap()
    expect(page).to_have_url(re.compile(r"date_from=.*section=athletes"))
    expect(page.locator("[data-audit-quick]").first).to_have_attribute("aria-current", "true")
    expect(page.locator("[data-audit-row]").first).to_be_visible()
    # A chip takes away its own choice and the pills follow.
    page.locator("[data-filter-name='date_from date_to']").tap()
    expect(page.locator("[data-audit-quick][aria-current]")).to_have_count(0)
    expect(page.locator("[data-filter-remove]")).to_have_count(1)
    assert page.evaluate(OVERFLOW) <= 1

    # In the history of one record a section takes the place of the record for good.
    who = page.request.get("/api/v1/athletes").json()
    one = (who["items"] if isinstance(who, dict) else who)[0]["id"]
    page.goto(f"/admin/audit?entity_type=athlete&entity_id={one}")
    expect(page.locator("[data-filter-remove]")).to_have_count(1)
    page.locator("[data-filter-toggle]").tap()
    panel.locator("select[name=entity_type]").select_option("section:core")
    expect(page).to_have_url(re.compile(r"/admin/audit\?entity_type=section%3Acore$"))
    expect(page.locator("[data-filter-remove]")).to_have_count(1)


def test_the_panel_of_a_wide_screen(page: Page) -> None:
    page.set_viewport_size({"width": 1280, "height": 800})
    login(page)
    page.goto("/athletes")
    more = page.locator(".filter-more")
    expect(more).not_to_be_visible()
    page.locator("[data-filter-toggle]").click()
    expect(more).to_be_visible()
    # Every fold is open: nothing to look for.
    for fold in page.locator("[data-filter-section]").all():
        assert fold.evaluate("(d) => d.open")
    page.locator("select[name='f.birthday']").select_option("month")
    expect(page).to_have_url(re.compile(r"f\.birthday=month"))
    expect(page.locator("#filter-count-more")).to_contain_text("1")
    assert page.evaluate(OVERFLOW) <= 1
    # Without a mouse: the chip is reached and taken off by the keyboard, the focus stays.
    page.locator("[data-filter-remove]").focus()
    page.keyboard.press("Enter")
    expect(page.locator("[data-filter-remove]")).to_have_count(0)
    expect(page.locator("[data-filter-toggle]")).to_be_focused()
    # The open panel is remembered on this screen.
    page.reload()
    expect(more).to_be_visible()
    page.locator("[data-filter-toggle]").click()
    expect(more).not_to_be_visible()


def test_the_first_click_after_a_search_is_not_lost(page: Page) -> None:
    """Leaving the search line asks for nothing: the results stay under the click."""
    page.set_viewport_size({"width": 1280, "height": 800})
    login(page)
    _child_and_adult(page)
    page.goto("/athletes")
    page.locator("#q").press_sequentially("фільтренко", delay=20)
    # The answer has come: the list may be long, so a name that is not on it says nothing.
    expect(page).to_have_url(re.compile(r"[?&]q="))
    expect(page.locator("#results")).to_contain_text("Фільтренко")
    expect(page.locator("#results")).not_to_contain_text("Фільтрович")
    expect(page.locator("#results")).not_to_have_attribute("aria-busy", "true")
    asked: list[str] = []
    page.on("request", lambda r: asked.append(r.url))
    page.locator("#q").evaluate("e => e.blur()")
    page.wait_for_timeout(700)
    assert asked == []


def test_an_odd_number_does_not_switch_the_filters_off(page: Page) -> None:
    page.set_viewport_size({"width": 1280, "height": 800})
    login(page)
    _child_and_adult(page)
    page.goto("/athletes?panel=1")
    years = page.locator("input[name='f.years.min']")
    years.fill("10.5")
    years.press("Tab")
    expect(page).to_have_url(re.compile(r"f\.years\.min=10"))
    page.locator("#q").fill("фільтрович")
    expect(page.locator("#results")).to_contain_text("Фільтрович")
    expect(page.locator("#results")).not_to_contain_text("Фільтренко")
    # A chosen birth date is read whole.
    born = page.locator("input[name='f.born.min']")
    assert born.evaluate("e => e.getBoundingClientRect().width") >= 130


def test_the_sheet_works_without_scripts(browser: Browser, base_url: str) -> None:
    context = browser.new_context(
        base_url=base_url, viewport={"width": 360, "height": 640}, locale="uk-UA"
    )
    page = context.new_page()
    login(page)
    plain = browser.new_context(
        base_url=base_url,
        viewport={"width": 360, "height": 640},
        java_script_enabled=False,
        storage_state=context.storage_state(),
    )
    sheet = plain.new_page()
    sheet.goto("/athletes?panel=1")
    sheet.locator("input[name='f.years.min']").fill("18")
    sheet.locator(".filter-sheet-foot button[type=submit]").click()
    expect(sheet).to_have_url(re.compile(r"f\.years\.min=18"))
    plain.close()
    context.close()
