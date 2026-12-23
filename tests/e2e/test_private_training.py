"""Private trainings on a phone: the administrator switches the plan setting on, adds a
training through the form, marks it held and sees what was written off; nothing is wider
than the screen."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.conftest import server_day
from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e


def _post(page: Page, url: str, body: dict[str, Any]) -> dict[str, Any]:
    csrf = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    r = page.request.post(url, data=body, headers={"X-CSRF-Token": csrf})
    assert r.status == 201, r.text()
    return dict(r.json())


def _fits(page: Page) -> None:
    wider = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wider <= 0, f"{page.url} is {wider}px wider than the screen"


@pytest.mark.parametrize("width", [390, 360])
def test_a_private_training_from_the_form_to_the_write_off(
    browser: Browser, base_url: str, width: int
) -> None:
    context = browser.new_context(
        base_url=base_url, viewport={"width": width, "height": 844}, has_touch=True
    )
    try:
        page = context.new_page()
        login(page)
        today = server_day()
        name = f"Приватний{width}"
        url = create_athlete(page, name, "Богдан", f"{today.year - 20}-03-03")
        plan = _post(
            page,
            "/api/v1/membership/plans",
            {"name": f"Вісім {width}", "price": "900", "duration_months": 1, "sessions_count": 8},
        )
        assert plan["counts_private"] is False
        _post(
            page,
            "/api/v1/membership",
            {
                "athlete_id": url.rsplit("/", 1)[-1],
                "plan_id": plan["id"],
                "start_date": today.isoformat(),
                "end_date": (today + timedelta(days=30)).isoformat(),
            },
        )

        page.goto("/private-trainings")
        _fits(page)
        page.locator("[data-private-add]").click()
        expect(page).to_have_url(re.compile(r"/private-trainings/new$"))
        _fits(page)
        page.fill("#f-athletes-q", name.lower())
        rows = page.locator("[data-private-picker] li:visible")
        expect(rows).to_have_count(1)
        rows.locator("input").check()
        page.fill("#f-place", "Малийзал" * 14)  # one word longer than the screen
        page.locator("[data-private-form] button[type=submit]").click()
        # The start is missing: said next to the field, and the choice is kept.
        expect(page.locator("#starts_at-error")).to_be_visible()
        expect(page.locator("[data-private-picker] input:checked")).to_have_count(1)
        page.fill("#f-starts_at", "18:30")
        page.locator("[data-private-form] button[type=submit]").click()

        expect(page.locator('[data-charge="not_counted"]')).to_be_visible()
        _fits(page)
        training = page.url
        page.goto("/admin/membership-plans")
        page.locator(f'details[data-fold="plan-{plan["id"]}"] > summary').click()
        form = page.locator(f'form[action="/admin/membership-plans/{plan["id"]}"]')
        form.locator('input[name="counts_private"]').check()
        form.locator("button.btn-primary[type=submit]").click()
        expect(form.locator('input[name="counts_private"]')).to_be_checked()
        page.wait_for_load_state("networkidle")

        page.goto(training)
        page.locator('[data-private-marks] button[value="held"]').click()
        expect(page.locator('[data-charge="charged"]')).to_contain_text("залишилось 7 з 8")
        page.goto("/private-trainings")
        row = page.locator("[data-private-row]").filter(has_text=name)
        expect(row).to_have_attribute("data-private-status", "held")
        _fits(page)
        # The new menu entry does not push the schedule out of the bar at the bottom.
        expect(page.locator('.bottom-nav a[href="/schedule"]')).to_be_visible()
        row.locator('button[value="planned"]').click()
        expect(row).to_have_attribute("data-private-status", "planned")
        row.locator('button[value="cancelled"]').click()
        expect(row).to_have_attribute("data-private-status", "cancelled")
        page.goto(url)
        page.click("[data-tabs] [data-tab=history]")
        expect(page.locator("[data-profile-private] li").first).to_be_visible()
        _fits(page)
    finally:
        context.close()
