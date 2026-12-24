"""Renewing many memberships at once in a browser: from the list to the result, a row is
opened and counted anew in place, the ticks are counted on the button; the page fits a phone
of 360 px. With ``SCM_SHOTS`` set to a folder the pages are saved there as pictures (made-up
people only)."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import server_day
from tests.e2e.test_membership_discounts import _fits, _post, _shot
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e
LONG = "Продовженко-Найдовшепрізвище"


def test_the_whole_list_is_renewed(page: Page) -> None:
    login(page)
    page.goto("/account/password")  # a page with the session's token
    today = server_day()
    month = {"name": "Місячний для продовження", "price": "1200", "duration_months": 1}
    season = {"name": "Сезонний", "price": "3000", "duration_months": 3}
    plan = _post(page, "/api/v1/membership/plans", month)
    other = _post(page, "/api/v1/membership/plans", season)
    ids = []
    for first in ("Перша", "Друга", "Третя"):
        body = {"last_name": LONG, "first_name": first, "birth_date": "1999-05-05"}
        who = _post(page, "/api/v1/athletes", body)
        term = {
            "start_date": (today - timedelta(days=26)).isoformat(),
            "end_date": (today + timedelta(days=3)).isoformat(),
        }
        ids.append(_post(page, "/api/v1/membership", {"athlete_id": who, "plan_id": plan, **term}))

    page.set_viewport_size({"width": 360, "height": 740})
    page.goto(f"/membership?tab=expiring&plan={plan}")
    _fits(page)
    page.locator("[data-renew-all]").click()
    # A row that has just come is ready at once, however long the page takes to settle.
    page.evaluate("htmx.config.defaultSettleDelay = 1000")
    rows = page.locator("[data-renewal]")
    expect(rows).to_have_count(3)
    button = page.locator("[data-renewals-do]")
    expect(button).to_contain_text("(3)")
    _fits(page)
    _shot(page, "renewals-phone")

    # A row is opened and counted anew where it stands; the others keep their ticks.
    page.uncheck(f"#rn-keep-{ids[2]}")
    expect(button).to_contain_text("(2)")
    row = page.locator(f"[data-renewal='{ids[0]}']")
    row.locator("[data-renewal-edit]").click()
    expect(page.locator(f"#rn-plan_id-{ids[0]}")).to_be_focused()
    page.select_option(f"#rn-plan_id-{ids[0]}", other)
    expect(row.locator("[data-renewal-price]")).to_contain_text(re.compile(r"3\s000"))
    expect(page.locator(f"#rn-base_price-{ids[0]}")).to_have_value("3000.00")
    page.fill(f"#rn-base_price-{ids[0]}", "2500")
    page.press(f"#rn-base_price-{ids[0]}", "Enter")  # counts the page anew, saves nothing
    expect(row.locator("[data-renewal-price]")).to_contain_text(re.compile(r"2\s500"))
    expect(page.locator("[data-renewal-fields]")).to_have_count(1)  # nobody else's row opened
    expect(page.locator(f"#rn-keep-{ids[2]}")).not_to_be_checked()
    expect(button).to_contain_text("(2)")
    _fits(page)
    _shot(page, "renewals-row-phone")

    # Nobody ticked: nothing to press.
    page.uncheck("[data-keep-all]") if page.is_checked("[data-keep-all]") else page.evaluate(
        "document.querySelectorAll('[data-keep]:checked').forEach(e => e.click())"
    )
    expect(button).to_be_disabled()
    page.check("[data-keep-all]")
    expect(button).to_contain_text("(3)")
    page.uncheck(f"#rn-keep-{ids[2]}")
    expect(page.locator("[data-keep-all]")).not_to_be_checked()

    page.set_viewport_size({"width": 1280, "height": 900})
    _shot(page, "renewals-light")
    page.evaluate("document.documentElement.classList.add('dark')")
    _shot(page, "renewals-dark")
    page.set_viewport_size({"width": 360, "height": 740})
    _shot(page, "renewals-phone-dark")
    button.click()
    expect(page.locator("[data-renewals-made]")).to_contain_text("2")
    expect(page.locator("[data-renewals-done]")).to_contain_text(re.compile(r"3\s700"))
    _fits(page)
    _shot(page, "renewals-done-phone")
    page.set_viewport_size({"width": 1280, "height": 900})
    _shot(page, "renewals-done")

    page.goto(f"/membership?tab=upcoming&plan={plan}")
    expect(page.locator("[data-memberships] tbody tr")).to_have_count(2)
    _shot(page, "upcoming")
    page.set_viewport_size({"width": 360, "height": 740})
    _fits(page)
    _shot(page, "upcoming-phone")
