"""A policy whose dates need checking, on a phone: its text has the width of the row."""

from __future__ import annotations

from datetime import timedelta

import pytest
from playwright.sync_api import Browser, expect

from tests.e2e.conftest import SERVER_ZONE, fits_width, server_day
from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_row_of_a_policy_is_readable_at_360(
    browser: Browser, base_url: str, scheme: str
) -> None:
    context = browser.new_context(
        base_url=base_url,
        viewport={"width": 360, "height": 800},
        has_touch=True,
        is_mobile=True,
        timezone_id=SERVER_ZONE,
        color_scheme=scheme,  # type: ignore[arg-type]
    )
    page = context.new_page()
    login(page)
    profile = create_athlete(page, f"Полісний{scheme}", "Тарас", "1996-06-06")
    day = server_day() + timedelta(days=30)
    token = {"X-CSRF-Token": page.request.get("/api/v1/auth/me").json()["csrf_token"]}
    made = page.request.post(
        "/api/v1/tournaments",
        data={"name": f"Відкритий кубок міста {scheme}", "starts_on": day.isoformat()},
        headers=token,
    )
    assert made.ok, made.text()
    body = {
        "provider": "Страхова компанія",
        "policy_number": "АБ-1234567890",
        "tournament_id": made.json()["id"],
        "valid_from": (day - timedelta(days=9)).isoformat(),
        "valid_until": (day - timedelta(days=8)).isoformat(),
    }
    athlete = profile.rsplit("/", 1)[1]
    put = page.request.post(f"/api/v1/athletes/{athlete}/insurance", data=body, headers=token)
    assert put.ok, put.text()
    page.goto(profile)
    page.evaluate("s => document.documentElement.classList.toggle('dark', s === 'dark')", scheme)
    check = page.locator("[data-dates-check]")
    tab = check.locator("xpath=ancestor::*[@data-tab-panel]").get_attribute("data-tab-panel")
    page.locator(f"[data-tab={tab}]").click()
    block = page.locator("details[data-block]", has=check)
    if block.get_attribute("open") is None:
        block.locator(".block-head").click()
    expect(check).to_be_visible()
    box, row = check.bounding_box(), check.locator("xpath=ancestor::summary").bounding_box()
    assert box and row and box["width"] >= 220, (box, row)
    assert row["x"] >= 0 and row["x"] + row["width"] <= 360
    fits_width(page)
    context.close()
