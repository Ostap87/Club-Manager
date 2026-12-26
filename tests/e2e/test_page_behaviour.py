"""The behaviour of every page in a browser (stage 2, task T2; docs/interface.md, "Page
behaviour"): a slow form cannot be sent twice, the confirm dialog starts on «Скасувати»,
tabs follow the arrow keys, a form with errors puts the focus on them, a failed HTMX
request gives the control its previous value back."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Browser, Page, Route, expect

from tests.e2e.conftest import open_folds
from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e

WEIGHTS = "#weight ul li"
ADD_WEIGHT = "#weight form[action$='/weight'] button[type=submit]"
PROBE = """selector => document.addEventListener("submit", () => setTimeout(() => {
  const button = document.querySelector(selector);
  sessionStorage.setItem("probe", JSON.stringify({
    disabled: button.disabled,
    busy: button.getAttribute("aria-busy"),
    bar: document.querySelector("[data-page-progress]").classList.contains("page-progress-on"),
  }));
}, 500), { once: true })"""


def _hold_posts(page: Page, pattern: str) -> list[Route]:
    """POSTs to `pattern` wait until the test lets them go: a server that answers slowly."""
    held: list[Route] = []

    def handle(route: Route) -> None:
        if route.request.method == "POST":
            held.append(route)
        else:
            route.continue_()

    page.route(pattern, handle)
    return held


def test_two_quick_clicks_add_one_record(page: Page) -> None:
    login(page)
    profile = create_athlete(page, "Двоклік", "Тарас", "1995-05-05")
    page.goto(profile + "#weight")
    held = _hold_posts(page, "**/weight")
    page.fill("#w-kg", "61.5")
    # Locators wait for a pending navigation, so the page notes its own state half a
    # second after the submit, in storage that outlives the page.
    page.evaluate(PROBE, ADD_WEIGHT)
    # Two clicks a quarter of a second apart, as in the audit (ST-1); a double click in
    # one go did not send a second POST in Chromium even without the lock. Plain mouse
    # clicks: a locator would wait for the navigation the first click started.
    button = page.locator(ADD_WEIGHT)
    button.scroll_into_view_if_needed()
    box = button.bounding_box()
    assert box
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.click(x, y)
    page.wait_for_timeout(250)
    page.mouse.click(x, y)
    page.wait_for_timeout(800)
    assert len(held) == 1
    with page.expect_navigation():
        held[0].continue_()
    page.unroute("**/weight")
    # While the answer was on its way the button was disabled and said it was busy.
    assert page.evaluate("JSON.parse(sessionStorage.getItem('probe'))") == {
        "disabled": True,
        "busy": "true",
        "bar": True,
    }
    # One record: the form, its token and its values went through once.
    expect(page.locator(WEIGHTS)).to_have_count(1)
    expect(page.locator(ADD_WEIGHT)).to_be_enabled()
    expect(page.locator(ADD_WEIGHT)).not_to_have_attribute("aria-busy", "true")

    # data-allow-resubmit: the form stays usable while its answer is on its way.
    held = _hold_posts(page, "**/weight")
    page.locator("#weight form[action$='/weight']").evaluate(
        "f => f.setAttribute('data-allow-resubmit', '')"
    )
    page.fill("#w-kg", "61.7")
    page.evaluate(PROBE, ADD_WEIGHT)
    page.locator(ADD_WEIGHT).click(no_wait_after=True)
    page.wait_for_timeout(800)
    assert len(held) == 1
    with page.expect_navigation():
        held[0].continue_()
    page.unroute("**/weight")
    assert page.evaluate("JSON.parse(sessionStorage.getItem('probe'))")["disabled"] is False
    expect(page.locator(WEIGHTS)).to_have_count(2)


def test_the_confirm_dialog_starts_on_cancel(page: Page) -> None:
    login(page)
    profile = create_athlete(page, "Діалогенко", "Ольга", "1994-04-04")
    page.goto(profile + "#weight")
    page.fill("#w-kg", "55")
    page.locator(ADD_WEIGHT).click()
    expect(page.locator(WEIGHTS)).to_have_count(1)

    dialog = page.locator("#confirm-dialog")
    trash = page.locator(f"{WEIGHTS} form[data-confirm] button")
    trash.click()
    expect(dialog).to_be_visible()
    expect(page.locator("[data-confirm-dialog-cancel]")).to_be_focused()
    expect(page.locator("#confirm-dialog-title")).to_have_text("Підтвердіть дію")
    expect(page.locator("[data-confirm-dialog-ok]")).to_have_text("Підтвердити")
    expect(page.locator("#confirm-dialog-message")).not_to_be_empty()
    # Enter presses «Скасувати»: nothing is deleted.
    page.keyboard.press("Enter")
    expect(dialog).to_be_hidden()
    page.reload()
    expect(page.locator(WEIGHTS)).to_have_count(1)

    # The trigger names the title and the button; the next dialog has its own texts again.
    page.locator(f"{WEIGHTS} form[data-confirm]").evaluate(
        "f => { f.dataset.confirmTitle = 'Видалити зважування?';"
        " f.dataset.confirmLabel = 'Видалити'; }"
    )
    page.locator(f"{WEIGHTS} form[data-confirm] button").click()
    expect(page.locator("#confirm-dialog-title")).to_have_text("Видалити зважування?")
    expect(page.locator("[data-confirm-dialog-ok]")).to_have_text("Видалити")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    page.reload()
    page.locator(f"{WEIGHTS} form[data-confirm] button").click()
    expect(page.locator("[data-confirm-dialog-ok]")).to_have_text("Підтвердити")
    with page.expect_navigation():
        page.locator("[data-confirm-dialog-ok]").click()
    expect(page.locator(WEIGHTS)).to_have_count(0)


def test_profile_tabs_follow_the_arrow_keys(page: Page) -> None:
    login(page)
    create_athlete(page, "Стрілочко", "Іван", "1993-03-03")
    tabs = page.locator("[role=tablist] [role=tab]")
    count = tabs.count()
    assert count > 2
    selected = page.locator("[role=tablist] [role=tab][aria-selected=true]")
    # One Tab stop: the selected tab.
    expect(page.locator("[role=tablist] [role=tab][tabindex='0']")).to_have_count(1)
    expect(page.locator("[role=tablist] [role=tab][tabindex='-1']")).to_have_count(count - 1)
    tabs.first.click()
    expect(tabs.first).to_have_attribute("aria-selected", "true")
    tabs.first.focus()

    page.keyboard.press("ArrowRight")
    expect(tabs.nth(1)).to_be_focused()
    expect(tabs.nth(1)).to_have_attribute("aria-selected", "true")
    expect(tabs.nth(1)).to_have_attribute("tabindex", "0")
    expect(tabs.first).to_have_attribute("tabindex", "-1")
    panel = tabs.nth(1).get_attribute("aria-controls")
    expect(page.locator(f"#{panel}")).to_be_visible()

    page.keyboard.press("End")
    expect(tabs.last).to_be_focused()
    expect(selected).to_have_count(1)
    expect(tabs.last).to_have_attribute("aria-selected", "true")
    page.keyboard.press("ArrowRight")  # wraps around
    expect(tabs.first).to_be_focused()
    page.keyboard.press("ArrowLeft")
    expect(tabs.last).to_be_focused()
    page.keyboard.press("Home")
    expect(tabs.first).to_be_focused()
    expect(tabs.first).to_have_attribute("aria-selected", "true")


def test_an_invalid_athlete_form_takes_the_focus_to_its_errors(page: Page) -> None:
    login(page)
    page.goto("/athletes/new")
    page.locator("form button[type=submit]").last.click()
    page.wait_for_load_state()
    errors = page.locator("[data-error-summary], [aria-invalid=true]")
    expect(errors.first).to_be_visible()
    # The summary when the form has one, else the first invalid field.
    expect(errors.first).to_be_focused()


def test_a_failed_switch_goes_back_when_offline(page: Page) -> None:
    login(page)
    page.goto("/admin/options")
    open_folds(page)
    switch = page.locator("[data-option] input[type=checkbox]").first
    before = switch.is_checked()
    page.route("**/admin/options", lambda route: route.abort("internetdisconnected"))
    switch.evaluate("c => c.click()")
    expect(page.locator(".toast-error")).to_contain_text("Немає зв'язку із сервером.")
    if before:
        expect(switch).to_be_checked()
    else:
        expect(switch).not_to_be_checked()
    page.unroute("**/admin/options")


def test_a_slow_htmx_form_is_busy_until_it_fails(page: Page) -> None:
    login(page)
    page.goto("/admin/options")
    open_folds(page)
    row = page.locator("[data-option]:has([data-option-save])").first
    save = row.locator("[data-option-save]")
    held = _hold_posts(page, "**/admin/options")
    save.click()
    expect(save).to_be_disabled()
    expect(save).to_have_attribute("aria-busy", "true")
    expect(row).to_have_attribute("aria-busy", "true")
    expect(page.locator("[data-page-progress]")).to_have_class(re.compile("page-progress-on"))
    page.wait_for_timeout(300)
    assert len(held) == 1
    held[0].abort("internetdisconnected")  # nothing is stored for the shared club
    expect(save).to_be_enabled()
    expect(save).not_to_have_attribute("aria-busy", "true")
    expect(row).not_to_have_attribute("aria-busy", "true")
    expect(page.locator("[data-page-progress]")).not_to_have_class(re.compile("page-progress-on"))
    page.unroute("**/admin/options")


def _say(page: Page, level: str, message: str) -> None:
    page.evaluate(
        "d => window.dispatchEvent(new CustomEvent('app:toast', {detail: d}))",
        {"level": level, "message": message},
    )


def test_an_error_stays_and_a_success_goes_away(page: Page) -> None:
    login(page)
    page.goto("/athletes")
    toasts = page.locator(".toast:visible")
    _say(page, "error", "Помилка")
    _say(page, "warning", "Застереження")
    _say(page, "success", "Збережено")
    expect(toasts).to_have_count(3)
    # Under the pointer nothing goes away, then the time is counted again.
    page.locator(".toast-success").hover()
    page.wait_for_timeout(5000)
    expect(page.locator(".toast-success")).to_be_visible()
    page.mouse.move(5, 5)
    expect(page.locator(".toast-success")).to_have_count(0, timeout=7000)
    page.wait_for_timeout(4500)  # past the eight seconds an error had
    expect(toasts).to_have_count(2)

    # Closed from the keyboard, one after another; the focus comes back to the page.
    before = page.locator("main a[href], main button").last
    before.focus()
    page.locator(".toast-error .toast-close").focus()
    page.keyboard.press("Enter")
    expect(page.locator(".toast-warning .toast-close")).to_be_focused()
    page.keyboard.press("Enter")
    expect(toasts).to_have_count(0)
    expect(before).to_be_focused()


def test_messages_do_not_pile_up(browser: Browser, base_url: str) -> None:
    context = browser.new_context(
        base_url=base_url,
        viewport={"width": 360, "height": 740},
        is_mobile=True,
        has_touch=True,
        locale="uk-UA",
    )
    page = context.new_page()
    login(page)
    page.goto("/athletes")
    toasts = page.locator(".toast:visible")
    for _ in range(5):
        _say(page, "error", "Немає зв'язку")
    expect(toasts).to_have_count(1)
    for i in range(4):
        _say(page, "error", f"Не вдалося зберегти зміни номер {i}. Спробуйте ще раз трохи згодом.")
    expect(toasts).to_have_count(2)
    expect(toasts.last).to_contain_text("номер 3")
    # News stands under the errors and takes the place of older news, not of an error.
    _say(page, "success", "Збережено")
    _say(page, "success", "Збережено ще раз")
    expect(page.locator(".toast-success:visible")).to_have_count(1)
    expect(page.locator(".toast-error:visible")).to_have_count(2)
    box = page.locator("[data-toasts]").bounding_box()
    assert box and box["height"] < 740 * 0.4
    for close in page.locator(".toast-close:visible").all():
        size = close.bounding_box()
        assert size and size["width"] >= 44 and size["height"] >= 44
    for left in (1, 0):
        page.locator(".toast-error:visible .toast-close").first.tap()
        expect(page.locator(".toast-error:visible")).to_have_count(left)
    expect(page.locator(".toast-error")).to_have_count(0)
    expect(toasts).to_have_count(0, timeout=7000)  # the success does not wait for the finger
    context.close()
