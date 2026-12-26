"""A rule about debts in a browser on a phone of 360 px: the choice shows only for this
kind, the first saving tells how many would hear, the second one saves."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import server_day
from tests.e2e.test_membership_discounts import _fits, _post, _shot
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e


def test_the_missed_debts_are_asked_about_before_saving(page: Page) -> None:
    login(page)
    page.goto("/account/password")  # a page with the session's token
    plan = {"name": "Місячний із боргом", "price": "1200", "duration_months": 1}
    who = {"last_name": "Боржникова", "first_name": "Проба", "birth_date": "1999-05-05"}
    term = {
        "plan_id": _post(page, "/api/v1/membership/plans", plan),
        "athlete_id": _post(page, "/api/v1/athletes", who),
        "start_date": (server_day() - timedelta(days=13)).isoformat(),
    }
    _post(page, "/api/v1/membership", term)

    page.set_viewport_size({"width": 360, "height": 740})
    page.goto("/notifications/rules/new")
    choice = page.locator("[data-include-missed]")
    expect(choice).to_be_hidden()
    page.fill("#f-name", "Борг за абонемент")
    page.select_option("#f-kind", "membership_debt")
    expect(choice).to_be_visible()
    page.fill("#f-days_before", "3")
    page.locator("input[name=user_ids]").first.check()
    page.check("#f-include_missed")
    _fits(page)
    save = page.locator("[data-save-bar] button[type=submit]")
    save.click()
    question = page.locator("[data-missed-question]")
    expect(question).to_be_visible()
    expect(question).to_contain_text(re.compile(r"щонайменше [1-9]"))
    expect(question).not_to_contain_text("Боржникова")
    expect(page.locator("#f-include_missed")).to_be_checked()
    expect(page.locator("#f-kind")).to_have_value("membership_debt")
    _fits(page)
    _shot(page, "debt-rule-phone")
    save.click()
    expect(page).to_have_url(re.compile(r"/notifications/rules$"))
    expect(page.locator("body")).to_contain_text("Борг за абонемент")
    _fits(page)
