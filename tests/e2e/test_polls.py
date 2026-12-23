"""A poll in the browser: from the broadcasts' window to an answer in the cabinet and the
results. The live server runs in "dev": Telegram and e-mail only log."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.conftest import server_day
from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e

PASSWORD = "Long-Enough-Pass-2026"


def _no_sideways_scroll(page: Page) -> None:
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"{page.url}: {wide}px too wide"


def _cabinet(page: Page, browser: Browser, base_url: str, last: str, username: str) -> Page:
    """An adult athlete with an account; the page is the athlete's own browser."""
    today = server_day()
    create_athlete(page, last, "Тест", today.replace(year=today.year - 20, day=1).isoformat())
    athlete_id = page.url.rstrip("/").split("/")[-1].split("?")[0]
    token = page.evaluate("document.querySelector('[name=csrf_token]').value")
    r = page.request.post(
        f"/api/v1/athletes/{athlete_id}/account/invitations",
        data={"relation": "self", "display_name": last},
        headers={"X-CSRF-Token": token},
    )
    assert r.status == 201, r.text()
    mine = browser.new_context(base_url=base_url, viewport={"width": 360, "height": 780})
    c = mine.new_page()
    c.goto("/invite/" + r.json()["url"].rsplit("/", 1)[-1])
    c.fill("[name=display_name]", last)
    c.fill("[name=username]", username)
    c.fill("[name=password]", PASSWORD)
    c.fill("[name=password2]", PASSWORD)
    c.locator("main form button[type=submit]").last.click()
    expect(c).to_have_url(re.compile(r"/my/edit\?a=.*first=1"))
    return c


def test_a_poll_from_the_window_to_the_results(page: Page, browser: Browser, base_url: str) -> None:
    login(page)
    c = _cabinet(page, browser, base_url, "Опитувальний", "poll.athlete")
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto("/broadcasts/new")
    page.fill("#f-title", "Турнір")
    page.fill("#f-text", "Чекаємо на відповідь.")
    page.locator("[name=message_type]").select_option("poll")
    page.locator("[data-type-show]").click()
    form = page.locator("[data-poll-form]")
    expect(form).to_be_visible()
    # The fields follow the kind: one's own question, or a participation to confirm.
    expect(page.locator("#f-question")).to_be_visible()
    expect(page.locator("#f-subject")).to_be_hidden()
    # A tick of the other kind is hidden with it and does not come along.
    page.locator("[name=anonymous]").check()
    page.locator("#f-kind").select_option("tournament")
    expect(page.locator("#f-question")).to_be_hidden()
    page.fill("#f-subject", "Кубок міста")
    page.fill("#f-closes_at", f"{server_day() + timedelta(days=3)}T18:00")
    page.locator("[data-pick=athletes] summary").click()
    page.get_by_label("Опитувальний").check()
    _no_sideways_scroll(page)
    page.locator("[data-check]").click()
    page.locator("[data-confirm-broadcast]").click()
    expect(page).to_have_url(re.compile(r"/broadcasts/[0-9A-Z]{26}$"))
    page.locator("[data-results]").click()
    expect(page.locator("[data-poll-waiting]")).to_contain_text("Опитувальний")
    results = page.url

    c.goto("/my")
    expect(c.locator('[data-portal-brief][href^="/my/polls"]')).to_contain_text("Кубок міста")
    c.goto("/my/polls")
    _no_sideways_scroll(c)
    c.get_by_label("Беру участь", exact=True).check()
    c.locator("[data-my-poll] button[type=submit]").click()
    expect(c.locator("[data-my-poll] .badge-success")).to_be_visible()

    page.goto(results)
    expect(page.locator("[data-poll-answers]")).to_contain_text("Беру участь")
    _no_sideways_scroll(page)
    # Closed by hand: the cabinet offers no form any more.
    page.locator('form[action$="/close"] button').click()
    page.locator("[data-confirm-dialog-ok]").click()
    expect(page.locator('form[action$="/close"]')).to_have_count(0)
    c.goto("/my/polls")
    expect(c.locator("[data-my-poll]")).to_contain_text("Беру участь")
    expect(c.locator("[data-my-poll] form")).to_have_count(0)
    c.context.close()
