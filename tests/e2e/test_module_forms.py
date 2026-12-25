"""Forms and dialogs of the modules in a browser (stage 2, task S2.F; audit A15): the
membership payment dialog is modal, Escape closes it and the focus goes back to the
button that opened it."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import server_day
from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e


_people = iter("АБВГДЕЖЗИК")


def _membership(page: Page) -> None:
    """A membership of a new athlete, opened. Each call has an athlete of its own: a
    second membership for the same days of the same person is asked about."""
    page.goto("/admin/membership-plans#new-plan")
    plan = page.locator("form[action='/admin/membership-plans']")
    plan.locator("input[name=name]").fill("Платіжний діалог")
    plan.locator("input[name=price]").fill("800")
    plan.locator("input[name=duration_months]").fill("1")
    plan.locator("button[type=submit]").click()
    page.wait_for_load_state("networkidle")
    profile = create_athlete(page, "Діалогова" + next(_people), "Олена", "1990-03-04")
    page.goto("/membership/new?athlete=" + profile.rsplit("/", 1)[1])
    option = page.locator("#ms-plan option", has_text="Платіжний діалог").first
    page.select_option("#ms-plan", option.get_attribute("value"))
    page.fill("#ms-start", server_day().isoformat())
    page.locator("form[action='/membership/new'] button[type=submit]").click()
    expect(page).to_have_url(re.compile(r"/membership/[0-9A-Z]{26}$"))


def test_the_payment_dialog_is_modal_and_gives_the_focus_back(page: Page) -> None:
    login(page)
    _membership(page)
    dialog = page.locator("[data-pay-dialog]")
    opener = dialog.locator("xpath=preceding-sibling::button")
    opener.click()
    expect(dialog).to_be_visible()
    assert dialog.evaluate("d => d.matches(':modal')")
    expect(page.locator("#pay-amount-" + page.url.rsplit("/", 1)[1])).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(opener).to_be_focused()
    opener.click()
    dialog.get_by_role("button", name=re.compile("Скасувати")).click()
    expect(dialog).to_be_hidden()
    expect(opener).to_be_focused()
    # A press inside the dialog released on the backdrop (a text selection dragged out)
    # keeps it open; a click on the backdrop itself closes it.
    opener.click()
    amount = page.locator("#pay-amount-" + page.url.rsplit("/", 1)[1])
    box = amount.bounding_box()
    page.mouse.move(box["x"] + 5, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.move(5, 5)
    page.mouse.up()
    expect(dialog).to_be_visible()
    page.mouse.click(5, 5)
    expect(dialog).to_be_hidden()
    expect(opener).to_be_focused()


def test_the_whole_debt_is_filled_in_by_its_button(page: Page) -> None:
    login(page)
    _membership(page)
    dialog = page.locator("[data-pay-dialog]")
    dialog.locator("xpath=preceding-sibling::button").click()
    amount = page.locator("#pay-amount-" + page.url.rsplit("/", 1)[1])
    expect(amount).to_have_value("")
    dialog.locator("[data-pay-whole]").click()
    page.keyboard.press("Escape")  # given up: the next time the field is empty again
    dialog.locator("xpath=preceding-sibling::button").click()
    expect(amount).to_have_value("")
    dialog.locator("[data-pay-whole]").click()
    expect(amount).to_have_value("800.00")
    expect(amount).to_be_focused()
    page.set_viewport_size({"width": 360, "height": 740})
    assert dialog.evaluate("d => d.scrollWidth <= d.clientWidth")
    dialog.locator("button[type=submit]").click()
    page.wait_for_load_state("networkidle")
    expect(page.locator("[data-pay-whole]")).to_have_count(0)


def test_a_refused_payment_reopens_the_dialog_with_the_values(page: Page) -> None:
    login(page)
    _membership(page)
    mid = page.url.rsplit("/", 1)[1]
    dialog = page.locator("[data-pay-dialog]")
    dialog.locator("xpath=preceding-sibling::button").click()
    page.fill("#pay-amount-" + mid, "12abc")
    page.fill("#pay-note-" + mid, "Готівкою на тренуванні")
    dialog.locator("button[type=submit]").click()
    page.wait_for_load_state("networkidle")
    expect(dialog).to_be_visible()
    assert dialog.evaluate("d => d.matches(':modal')")
    expect(dialog.locator("[data-error-summary]")).to_be_focused()
    expect(page.locator("#pay-amount-" + mid)).to_have_value("12abc")
    expect(page.locator("#pay-amount-" + mid)).to_have_attribute("aria-invalid", "true")
    expect(page.locator("#pay-note-" + mid)).to_have_value("Готівкою на тренуванні")
    page.fill("#pay-amount-" + mid, "300")
    dialog.locator("button[type=submit]").click()
    page.wait_for_load_state("networkidle")
    expect(dialog).to_be_hidden()
    expect(page.locator("main")).to_contain_text("Готівкою на тренуванні")


def test_a_payment_above_the_debt_is_asked_about_in_the_dialog(page: Page) -> None:
    login(page)
    _membership(page)
    mid = page.url.rsplit("/", 1)[1]
    dialog = page.locator("[data-pay-dialog]")
    dialog.locator("xpath=preceding-sibling::button").click()
    page.fill("#pay-amount-" + mid, "8000")  # the membership costs 800: a zero too many
    dialog.locator("button[type=submit]").click()
    page.wait_for_load_state("networkidle")
    # Asked, with the sum kept; nothing is saved yet.
    expect(dialog).to_be_visible()
    expect(dialog.locator("[data-error-summary]")).to_contain_text("Сума більша")
    expect(page.locator("#pay-amount-" + mid)).to_have_value("8000")
    expect(dialog.locator("button[type=submit]")).to_have_text("Усе одно зберегти")
    # A corrected sum is another payment: it is saved without a second question.
    page.fill("#pay-amount-" + mid, "300")
    dialog.locator("button[type=submit]").click()
    page.wait_for_load_state("networkidle")
    expect(dialog).to_be_hidden()
    expect(page.locator("main")).to_contain_text("Усього сплачено")
    # The same payment once more: asked, and saving again is the answer.
    dialog.locator("xpath=preceding-sibling::button").click()
    page.fill("#pay-amount-" + mid, "300")
    dialog.locator("button[type=submit]").click()
    page.wait_for_load_state("networkidle")
    expect(dialog).to_be_visible()
    expect(dialog.locator("[data-error-summary]")).to_contain_text("Таку саму оплату")
    dialog.locator("button[type=submit]").click()
    page.wait_for_load_state("networkidle")
    expect(dialog).to_be_hidden()
    expect(page.locator("main")).to_contain_text("Усього сплачено: 600")


def test_the_payment_dialog_opens_without_show_modal(page: Page) -> None:
    page.add_init_script("delete HTMLDialogElement.prototype.showModal")
    login(page)
    _membership(page)
    dialog = page.locator("[data-pay-dialog]")
    dialog.locator("xpath=preceding-sibling::button").click()
    expect(dialog).to_be_visible()
    expect(page.locator("#pay-amount-" + page.url.rsplit("/", 1)[1])).to_be_focused()


def test_the_athlete_save_bar_stays_above_the_phone_bar_with_errors(page: Page) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    login(page)
    page.goto("/athletes/new")
    page.locator("[data-save-bar] button[type=submit]").click()
    expect(page.locator("[data-error-summary]")).to_be_visible()
    page.evaluate("window.scrollTo(0, 0)")
    save = page.locator("[data-save-bar] button[type=submit]").bounding_box()
    nav = page.locator("[data-bottom-nav]").bounding_box()
    assert save["y"] + save["height"] <= nav["y"]
