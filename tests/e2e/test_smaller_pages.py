"""The long pages of the staff cut into parts, on a phone: a row opens the form of one
record, an address with a fragment opens its row, reports begin with a list of questions,
«Вибув» is one tap away, and the rest of the blocks of the home page come on request."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e

PHONE = {"width": 390, "height": 844}
OVERFLOW = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
SCREENS = "document.documentElement.scrollHeight / window.innerHeight"


@pytest.fixture
def phone(browser: Browser, base_url: str) -> Page:
    context = browser.new_context(
        base_url=base_url,
        viewport=PHONE,
        is_mobile=True,
        has_touch=True,
        locale="uk-UA",
        reduced_motion="reduce",
    )
    page = context.new_page()
    login(page)
    yield page
    context.close()


def test_a_record_of_a_list_opens_by_a_tap(phone: Page) -> None:
    phone.goto("/admin/ranks")
    assert phone.evaluate(SCREENS) <= 3
    row = phone.locator("details.fold-item").first
    name = row.locator("input[name=name], input[name=label]").first
    expect(name).to_be_hidden()
    row.locator("summary").tap()
    expect(name).to_be_visible()
    # By keyboard too, and the form that adds a record is a row of its own.
    row.locator("summary").press("Enter")
    expect(name).to_be_hidden()
    phone.goto("/admin/ranks#new-r")
    expect(phone.locator("details#new-r")).to_have_attribute("open", "")
    assert phone.evaluate(OVERFLOW) <= 0


@pytest.mark.parametrize("width", [390, 320])
def test_settings_pages_are_short_and_a_fragment_opens_its_row(phone: Page, width: int) -> None:
    phone.set_viewport_size({"width": width, "height": 844})
    for path in ("/admin/options", "/admin/modules", "/admin/interface", "/admin/permissions"):
        phone.goto(path)
        assert phone.evaluate(SCREENS) <= 3.5, path
        assert phone.evaluate(OVERFLOW) <= 0, path
    phone.goto("/admin/options#option-core-timezone")
    expect(phone.locator("[data-option='core.timezone'] select[name=value]")).to_be_visible()


def test_reports_begin_with_questions(phone: Page) -> None:
    # First in the alphabet: the club of these tests has more people than one page shows.
    create_athlete(phone, "Аазвітенко", "Ніна", "1992-05-06")
    phone.goto("/reports")
    assert phone.evaluate(SCREENS) <= 3
    phone.get_by_role("link", name=re.compile("^Контакти й батьки")).tap()
    expect(phone).to_have_url(re.compile(r"/reports\?k=contacts$"))
    expect(phone.locator("h1")).to_have_text("Контакти й батьки")
    expect(phone.locator("table").first).to_contain_text("Аазвітенко")
    more = phone.locator("[data-report-more]")
    expect(more).not_to_have_attribute("open", "")
    more.locator("summary").first.tap()
    expect(more).to_have_attribute("open", "")
    # The panel says what was chosen on the page, and offers the way back.
    expect(phone.locator("[data-filters-reset]")).to_have_count(0)
    unused = more.locator("details:has(label input) [data-filters-used='0']").first
    count = phone.locator(f"#{unused.get_attribute('id')}")
    fold = more.locator("details").filter(has=count)
    fold.locator("summary").tap()
    fold.locator("label:has(input:not([value='']))").first.tap()
    expect(count).to_have_attribute("data-filters-used", "1")
    phone.locator("[data-filters-reset]").tap()
    expect(phone).to_have_url(re.compile(r"/reports\?k=contacts$"))
    expect(phone.locator("[data-filters-reset]")).to_have_count(0)
    assert phone.evaluate(OVERFLOW) <= 0


def test_who_left_is_one_tap_away(phone: Page) -> None:
    url = create_athlete(phone, "Вибувайло", "Петро", "1991-05-06")
    csrf = phone.request.get("/api/v1/auth/me").json()["csrf_token"]
    r = phone.request.patch(
        "/api/v1/athletes/" + url.rsplit("/", 1)[1],
        data={"status": "left"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r.ok, r.text()
    phone.goto("/athletes?q=Вибувайло")
    expect(phone.locator("[data-empty=left]")).to_be_visible()
    phone.locator("[data-left-toggle=show]").first.tap()
    expect(phone.get_by_text("Вибувайло").first).to_be_visible()
    expect(phone.locator("[data-left-toggle=hide]").first).to_be_visible()


def test_the_rest_of_the_home_blocks_come_on_request(phone: Page) -> None:
    phone.goto("/")
    more = phone.locator("[data-home-more]")
    expect(more).to_be_visible()
    before = phone.locator(".home-blocks > *:visible").count()
    more.tap()
    expect(more).to_be_hidden()
    assert phone.locator(".home-blocks > *:visible").count() > before
    assert phone.evaluate(OVERFLOW) <= 0
