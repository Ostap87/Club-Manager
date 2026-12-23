"""The page of one training in a real browser (A1): the fields follow the chosen change,
the schedule shows it crossed out, and nothing scrolls sideways on a phone."""

from __future__ import annotations

import re
from typing import Any

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import server_day
from tests.e2e.test_groups import _member_club
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

REASON = "Зал зайнято змаганнями"
# How much wider than the window the page is, and what sticks out.
WIDE = """() => {
  const w = document.documentElement.clientWidth
  const out = [...document.querySelectorAll("body *")]
    .filter(e => e.getBoundingClientRect().right > w + 1)
    .map(e => e.tagName + "." + String(e.className).slice(0, 80))
  return [document.documentElement.scrollWidth - w, out.slice(0, 6)]
}"""


def _api(page: Page, method: str, path: str, body: Any = None) -> Any:
    token = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    r = page.request.fetch(
        f"/api/v1{path}", method=method, data=body, headers={"X-CSRF-Token": token}
    )
    assert r.ok, f"{r.status} {r.text()}"
    return r.json()


def _training(page: Page, name: str) -> tuple[str, str]:
    """A group with a training today: its id and the address of the training's page."""
    page.goto("/schedule/groups/new")
    if not page.locator("[data-group-form]").count():
        _member_club(page, "Груповий")
        page.goto("/schedule/groups/new")
    club = page.locator("#f-member_club_id option:not([value=''])").first.get_attribute("value")
    today = server_day()
    me = page.request.get("/api/v1/auth/me").json()["id"]
    group = _api(
        page, "POST", "/groups", {"name": name, "member_club_id": club, "coach_user_id": me}
    )["id"]
    slot = _api(
        page,
        "POST",
        f"/groups/{group}/slots",
        {
            "weekday": today.isoweekday(),
            "starts_at": "18:00",
            "ends_at": "19:30",
            "place": "Великий зал",
            "started_on": today.isoformat(),
        },
    )["id"]
    return group, f"/schedule/groups/{group}/trainings/{slot}/{today.isoformat()}"


def _no_sideways_scroll(page: Page) -> None:
    wide, who = page.evaluate(WIDE)
    assert wide <= 0, (page.url, wide, who)


def test_a_training_is_cancelled_and_brought_back(page: Page) -> None:
    login(page)
    group, url = _training(page, "Скасована група")
    page.goto(f"/schedule/groups/{group}")
    page.locator("[data-trainings] [data-change-link]").first.click()
    expect(page).to_have_url(re.compile(re.escape(url)))
    form = page.locator("[data-change-form]")
    expect(form.locator("[data-fields=moved]")).to_be_hidden()
    expect(form.locator("[data-fields=substitute]")).to_be_hidden()
    form.get_by_text("Перенести", exact=True).click()
    expect(form.locator("[data-fields=moved]")).to_be_visible()
    expect(form.locator("[data-fields=substitute]")).to_be_visible()
    form.get_by_text("Скасувати тренування", exact=True).click()
    expect(form.locator("[data-fields=moved]")).to_be_hidden()
    # Without a reason: the summary leads to the field, the choice is kept.
    form.locator("[data-save-bar] button[type=submit]").click()
    summary = page.locator("[data-error-summary]")
    expect(summary).to_be_focused()
    summary.locator('a[href="#f-reason"]').click()
    expect(page.locator("#f-reason")).to_be_focused()
    page.fill("#f-reason", REASON)
    page.locator("[data-change-form] [data-save-bar] button[type=submit]").click()
    expect(page.locator("[data-change-now=cancelled]")).to_contain_text(REASON)

    page.goto("/schedule")
    cell = page.locator(f"[data-slot='{group}']")
    expect(cell).to_have_attribute("data-state", "cancelled")
    expect(cell.locator("s")).to_have_text("18:00–19:30")
    expect(cell).to_contain_text(REASON)
    page.goto("/attendance")
    expect(page.locator("[data-training-closed=cancelled]").first).to_contain_text(REASON)

    page.goto(url)
    page.locator("[data-withdraw]").click()
    page.locator("[data-confirm-dialog-ok]").click()
    expect(page.locator("[data-change-now]")).to_have_count(0)
    page.goto("/schedule")
    expect(page.locator(f"[data-slot='{group}'] s")).to_have_count(0)


@pytest.mark.parametrize("width", [360, 390])
def test_the_pages_fit_a_phone(page: Page, width: int) -> None:
    page.set_viewport_size({"width": width, "height": 844})
    login(page)
    group, url = _training(page, "Довганазваоднимсловомбезпробілівдлявузькогоекрана" + str(width))
    page.goto(url)
    page.locator("[data-change-form]").get_by_text("Перенести", exact=True).click()
    _no_sideways_scroll(page)
    page.fill("#f-new_starts_at", "20:00")
    page.fill("#f-new_ends_at", "")
    page.fill("#f-reason", "Причинадовгимсловомбезпробілів" * 5)
    page.locator("[data-change-form] [data-save-bar] button[type=submit]").click()
    expect(page.locator("[data-change-now=moved]")).to_contain_text("20:00–21:30")
    for path in (
        url,
        "/schedule",
        f"/schedule/groups/{group}",
        "/attendance",
        "/attendance/day",
        "/",
    ):
        page.goto(path)
        _no_sideways_scroll(page)
