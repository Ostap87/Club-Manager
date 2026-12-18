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


def _membership(page: Page) -> None:
    page.goto("/admin/membership-plans")
    plan = page.locator("form[action='/admin/membership-plans']")
    plan.locator("input[name=name]").fill("Платіжний діалог")
    plan.locator("input[name=price]").fill("800")
    plan.locator("input[name=duration_months]").fill("1")
    plan.locator("button[type=submit]").click()
    page.wait_for_load_state("networkidle")
    profile = create_athlete(page, "Діалогова", "Олена", "1990-03-04")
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
