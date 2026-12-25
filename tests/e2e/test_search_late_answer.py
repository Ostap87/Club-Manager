"""The search of the top bar when the answer is slow: Enter waits for the answer to what is
typed now, and a closed search opens nothing (static/js/search.js)."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, Route, expect

from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e

PROFILE = re.compile(r"/athletes/[0-9A-Z]{26}$")
HOME = re.compile(r"/account/password$")
FOCUS = "document.activeElement.id || document.activeElement.tagName"


def _hold(page: Page) -> list[Route]:
    """The answers of the search wait until the test lets them go."""
    held: list[Route] = []
    page.route("**/search?*", held.append)
    return held


def _wait_for(page: Page, held: list[Route], count: int) -> None:
    for _ in range(100):
        if len(held) >= count:
            return
        page.wait_for_timeout(50)
    raise AssertionError(f"{len(held)} searches of {count} were sent")


def _answer(page: Page, route: Route) -> None:
    with page.expect_response("**/search?*"):
        route.continue_()
    page.wait_for_timeout(400)  # time enough to swap the answer and to leave the page


def _asked(page: Page, held: list[Route], text: str) -> None:
    """The search is open, `text` is asked for and Enter was pressed before the answer."""
    count = len(held)
    page.fill("#quick-search-input", text)
    page.keyboard.press("Enter")
    _wait_for(page, held, count + 1)


@pytest.fixture
def search(page: Page) -> Page:
    login(page)
    create_athlete(page, "Пізненко", "Олег", "1995-05-05")
    page.goto("/account/password")
    page.keyboard.press("Control+k")
    expect(page.locator("#quick-search")).to_be_visible()
    return page


@pytest.mark.parametrize("way", ["button", "backdrop", "script"])
def test_a_closed_search_opens_nothing(search: Page, way: str) -> None:
    page = search
    dialog = page.locator("#quick-search")
    held = _hold(page)
    _asked(page, held, "пізнен")
    if way == "button":
        page.click("[data-quick-search-close]")
    elif way == "backdrop":
        page.mouse.click(3, 3)
    else:
        dialog.evaluate("d => d.close()")
    expect(dialog).to_be_hidden()
    focus = page.evaluate(FOCUS)
    _answer(page, held[0])
    expect(page).to_have_url(HOME)
    assert page.evaluate(FOCUS) == focus
    # The search still works: what was typed is there, and Enter opens the first result.
    page.keyboard.press("Control+k")
    expect(page.locator("[data-quick-item]")).to_have_count(1)
    page.keyboard.press("Enter")
    expect(page).to_have_url(PROFILE)


def test_escape_opens_nothing(search: Page) -> None:
    """In Chromium the first Escape empties the field, the second closes the search."""
    page = search
    held = _hold(page)
    _asked(page, held, "пізнен")
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    expect(page.locator("#quick-search")).to_be_hidden()
    focus = page.evaluate(FOCUS)
    _wait_for(page, held, 2)  # the emptied field asks again; htmx drops the first request
    _answer(page, held[1])
    expect(page).to_have_url(HOME)
    assert page.evaluate(FOCUS) == focus


def test_a_search_opened_again_before_the_answer_waits_for_a_new_enter(search: Page) -> None:
    page = search
    held = _hold(page)
    _asked(page, held, "пізнен")
    page.click("[data-quick-search-close]")
    page.keyboard.press("Control+k")
    expect(page.locator("#quick-search")).to_be_visible()
    _answer(page, held[0])
    expect(page).to_have_url(HOME)
    expect(page.locator("#quick-search")).to_be_visible()
    expect(page.locator("#quick-search-input")).to_be_focused()
    expect(page.locator("[data-quick-item]")).to_have_count(1)
    page.keyboard.press("Enter")
    expect(page).to_have_url(PROFILE)


def test_enter_waits_for_the_answer_to_the_present_text(page: Page) -> None:
    """The answer to the older text comes while the newer one is not asked for yet (the
    field waits 200 ms): the clock of the page stands still to hold that moment."""
    login(page)
    create_athlete(page, "Пізненко", "Олег", "1995-05-05")
    newer = create_athlete(page, "Новішенко", "Ігор", "1995-05-05")
    page.clock.install()
    page.goto("/account/password")
    page.keyboard.press("Control+k")
    held = _hold(page)
    page.fill("#quick-search-input", "пізнен")
    _wait_for(page, held, 1)
    page.clock.pause_at(page.evaluate("Date.now()") / 1000 + 5)
    page.fill("#quick-search-input", "новішен")
    page.keyboard.press("Enter")
    _answer(page, held[0])
    expect(page.locator("[data-quick-item]")).to_contain_text("Пізненко")
    expect(page).to_have_url(HOME)
    page.clock.resume()
    _wait_for(page, held, 2)
    held[1].continue_()
    expect(page).to_have_url(newer)


def test_enter_does_not_open_a_row_of_the_entity_searched_before(search: Page) -> None:
    page = search
    page.fill("#quick-search-input", "пізнен")
    expect(page.locator("[data-quick-item]")).to_have_count(1)
    held = _hold(page)
    page.click("label:has([data-search-scope=clubs])")
    _wait_for(page, held, 1)
    page.focus("#quick-search-input")
    page.keyboard.press("Enter")  # the rows on the screen are still athletes
    _answer(page, held[0])
    expect(page).to_have_url(HOME)
    expect(page.locator("[data-quick-none]")).to_be_visible()


@pytest.mark.parametrize("closed", [False, True])
@pytest.mark.parametrize("status", [500, 403])
def test_a_refused_search_says_so(search: Page, status: int, closed: bool) -> None:
    page = search
    held = _hold(page)
    _asked(page, held, "пізнен")
    if closed:
        page.click("[data-quick-search-close]")
        expect(page.locator("#quick-search")).to_be_hidden()
    focus = page.evaluate(FOCUS)
    body = '<div role="alert" data-quick-forbidden>Недоступно</div><ul id="quick-search-list"></ul>'
    with page.expect_response("**/search?*"):
        held[0].fulfill(status=status, content_type="text/html", body=body)
    said = page.locator("[data-quick-error]" if status == 500 else "[data-quick-forbidden]")
    expect(said).to_have_count(1)
    expect(page).to_have_url(HOME)
    assert page.evaluate(FOCUS) == focus
    if closed:
        page.keyboard.press("Control+k")
    expect(said).to_be_visible()
    if status == 500:
        page.unroute("**/search?*")
        page.click("[data-search-retry]")
        expect(page.locator("[data-quick-item]")).to_have_count(1)
        expect(page).to_have_url(HOME)  # Enter was pressed for the answer that failed


def test_an_error_for_the_older_text_does_not_cancel_enter(page: Page) -> None:
    login(page)
    profile = create_athlete(page, "Помилченко", "Олег", "1995-05-05")
    page.clock.install()
    page.goto("/account/password")
    page.keyboard.press("Control+k")
    held = _hold(page)
    page.fill("#quick-search-input", "щось інше")
    _wait_for(page, held, 1)
    page.clock.pause_at(page.evaluate("Date.now()") / 1000 + 5)
    page.fill("#quick-search-input", "помилчен")
    page.keyboard.press("Enter")
    with page.expect_response("**/search?*"):
        held[0].fulfill(status=500, body="broken")
    page.wait_for_timeout(300)
    page.clock.resume()
    _wait_for(page, held, 2)
    held[1].continue_()
    expect(page).to_have_url(profile)
