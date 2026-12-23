"""Video lessons in a real browser: the administrator adds a lesson, an athlete with a
cabinet sees it, the link opens in a new tab, and the athlete marks it as watched."""

from __future__ import annotations

import re
from datetime import date

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.conftest import server_day
from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e

PASSWORD = "Lesson-Cabinet-Pass-2026"


def test_a_lesson_reaches_the_cabinet(page: Page, browser: Browser, base_url: str) -> None:
    login(page)
    page.goto("/lessons/new")
    page.fill("#f-title", "Захист від проходу E2E")
    page.fill("#f-url", "https://youtu.be/abcdefghijk?si=tracking")
    page.select_option("#f-target", "all")
    page.locator("[data-lesson-form] button[type=submit]").click()
    expect(page).to_have_url(re.compile(r"/lessons$"))
    link = page.locator("[data-lesson-link]", has_text="Захист від проходу E2E")
    expect(link).to_have_attribute("href", "https://www.youtube.com/watch?v=abcdefghijk")
    expect(link).to_have_attribute("target", "_blank")
    expect(link).to_have_attribute("rel", "noopener noreferrer")

    athlete_url = create_athlete(
        page, "Урочний", "Глядач", date(server_day().year - 20, 3, 3).isoformat()
    )
    athlete_id = athlete_url.rsplit("/", 1)[-1]
    csrf = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    r = page.request.post(
        f"/api/v1/athletes/{athlete_id}/account/invitations",
        data={"relation": "self", "display_name": "Глядач"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r.status == 201, r.text()
    invite = r.json()["url"]

    context = browser.new_context(base_url=base_url)
    try:
        cabinet = context.new_page()
        cabinet.goto("/invite/" + invite.rsplit("/", 1)[-1])
        cabinet.fill("#f-username", "e2e-lessons")
        cabinet.fill("#f-password", PASSWORD)
        cabinet.fill("#f-password2", PASSWORD)
        cabinet.locator("form button[type=submit]").last.click()
        cabinet.wait_for_load_state("networkidle")
        cabinet.goto("/my")
        expect(cabinet.locator('[data-portal-brief][href^="/my/lessons"]')).to_contain_text(
            "Захист від проходу E2E"
        )
        cabinet.goto("/my/lessons")
        row = cabinet.locator("[data-my-lesson]").first
        expect(row).to_contain_text("Захист від проходу E2E")
        expect(row.locator("[data-lesson-link]")).to_have_attribute("target", "_blank")
        row.locator("[data-lesson-watch=off]").click()
        expect(cabinet.locator("[data-lesson-watch=on]")).to_have_count(1)
    finally:
        context.close()

    page.goto("/lessons")
    expect(page.locator("[data-lesson-watched]").first).to_have_attribute(
        "data-lesson-watched", "1"
    )


def test_an_error_link_brings_the_field_above_the_save_bar_on_a_phone(page: Page) -> None:
    """On a phone the sticky save bar and the bottom nav cover the lower edge of the screen:
    a link of the error summary must put its field in plain view, not leave it behind them
    (the browser does not scroll on focus when the field is inside the viewport)."""
    login(page)
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto("/lessons/new")
    page.fill("#f-sort_order", "999999")
    page.locator("[data-lesson-form] [data-save-bar] button[type=submit]").click()
    summary = page.locator("[data-error-summary]")
    expect(summary).to_be_focused()
    link = summary.locator('a[href="#f-sort_order"]')
    expect(link).to_have_count(1)
    field = page.locator("#f-sort_order")
    bar = page.locator("[data-lesson-form] [data-save-bar]")
    # Put the field at the very bottom of the screen, under the save bar, then follow the
    # link from the keyboard so that nothing else scrolls the page.
    field.evaluate(
        "el => window.scrollBy(0, el.getBoundingClientRect().bottom - window.innerHeight + 4)"
    )
    assert field.evaluate("el => el.getBoundingClientRect().bottom") > bar.evaluate(
        "el => el.getBoundingClientRect().top"
    )
    link.evaluate("el => el.focus({preventScroll: true})")
    page.keyboard.press("Enter")
    expect(field).to_be_focused()
    field_bottom = field.evaluate("el => el.getBoundingClientRect().bottom")
    bar_top = bar.evaluate("el => el.getBoundingClientRect().top")
    assert field_bottom <= bar_top, (field_bottom, bar_top)
