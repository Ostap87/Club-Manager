"""«Права тренерів» on a phone and on wider screens (settings.md 4.4): one coach as a list
under 768 px, the table with a capped, opaque first column from there."""

from __future__ import annotations

import re
import uuid

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.conftest import open_folds
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

PHONE = {"width": 390, "height": 844}
OVERFLOW = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
FIRST_COLUMN = """() => {
  const th = document.querySelector('[data-matrix] tbody tr:not(.matrix-group) th');
  const style = getComputedStyle(th);
  return {
    width: th.getBoundingClientRect().width,
    table: document.querySelector('[data-matrix]').getBoundingClientRect().width,
    background: style.backgroundColor,
    position: style.position,
  };
}"""
# Whether the select was disabled while its change was being saved.
WATCH_DISABLED = """(id) => {
  window.__levelDisabled = false;
  new MutationObserver((changes) => {
    for (const c of changes) {
      if (c.target.id === id && c.target.disabled) window.__levelDisabled = true;
    }
  }).observe(document.body, { attributes: true, attributeFilter: ['disabled'], subtree: true });
}"""


def _coach(page: Page) -> str:
    """A new coach of the e2e club; his id."""
    token = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    name = f"rights-{uuid.uuid4().hex[:8]}"
    body = {
        "username": name,
        "display_name": f"Тренер {name}",
        "role": "coach",
        "password": "Rights-Coach-Pass-2026!",
    }
    r = page.request.post("/api/v1/admin/users", data=body, headers={"X-CSRF-Token": token})
    assert r.ok, (r.status, r.text())
    return str(r.json()["id"])


def test_one_coach_list_on_a_phone(browser: Browser, base_url: str) -> None:
    context = browser.new_context(
        base_url=base_url, viewport=PHONE, is_mobile=True, has_touch=True, locale="uk-UA"
    )
    page = context.new_page()
    login(page)
    coach = _coach(page)
    page.goto("/admin/permissions")

    # The list, not the table; no switch between the two; the legend is folded.
    expect(page.locator("[data-matrix]")).not_to_be_visible()
    expect(page.locator("[data-view-switch]").first).not_to_be_visible()
    expect(page.locator("[data-coach-list]")).to_be_visible()
    expect(page.locator("[data-legend-fold]")).not_to_have_attribute("open", "")
    expect(page.locator("[data-never-delete]")).to_be_visible()
    assert page.evaluate(OVERFLOW) <= 1

    # Another coach is picked from the list.
    page.locator("#f-coach").select_option(coach)
    expect(page).to_have_url(re.compile(rf"/admin/permissions\?coach={coach}$"))
    listing = page.locator(f"[data-coach-list='{coach}']")
    expect(listing).to_be_visible()
    expect(listing.locator("[data-delete-row]")).to_contain_text("Лише адміністратори")
    assert page.evaluate(OVERFLOW) <= 1

    # A level changes in place: a toast, the same select keeps the focus; 44 px to tap.
    open_folds(page)
    level = listing.locator("[data-coach-row] select.level-select").first
    select_id = level.get_attribute("id")
    assert select_id and select_id.startswith(f"lv-l-{coach}-")
    box = level.bounding_box()
    assert box and box["height"] >= 44
    level.focus()
    page.evaluate(WATCH_DISABLED, select_id)
    level.select_option("read")
    expect(page.locator("[data-toasts]")).to_contain_text("Права оновлено.")
    assert page.evaluate("window.__levelDisabled") is True
    same = page.locator(f"#{select_id}")
    expect(same).to_have_value("read")
    expect(same).to_be_enabled()
    expect(same).to_be_focused()
    expect(
        same.locator("xpath=following-sibling::button[contains(@class,'level-clear')]")
    ).to_be_visible()
    context.close()


def test_table_first_column_is_capped_and_opaque(browser: Browser, base_url: str) -> None:
    context = browser.new_context(
        base_url=base_url, viewport={"width": 1280, "height": 900}, locale="uk-UA"
    )
    page = context.new_page()
    login(page)
    _coach(page)
    page.goto("/admin/permissions")
    expect(page.locator("[data-matrix]")).to_be_visible()
    expect(page.locator("[data-coach-list]")).not_to_be_visible()
    column = page.evaluate(FIRST_COLUMN)
    assert column["position"] == "sticky"
    assert column["width"] <= 256
    assert column["background"] not in ("rgba(0, 0, 0, 0)", "transparent")
    context.close()


def test_tablet_shows_the_list_and_the_table_on_request(browser: Browser, base_url: str) -> None:
    context = browser.new_context(
        base_url=base_url, viewport={"width": 820, "height": 1180}, locale="uk-UA"
    )
    page = context.new_page()
    login(page)
    _coach(page)
    page.goto("/admin/permissions")
    expect(page.locator("[data-coach-list]")).to_be_visible()
    expect(page.locator("[data-matrix]")).not_to_be_visible()
    switch = page.locator("[data-view-switch]:visible")
    expect(switch).to_have_count(1)
    switch.locator("a[href='/admin/permissions?view=all']").click()
    expect(page).to_have_url(re.compile(r"\?view=all$"))
    expect(page.locator("[data-matrix]")).to_be_visible()
    expect(page.locator("[data-coach-list]")).not_to_be_visible()
    column = page.evaluate(FIRST_COLUMN)
    assert column["width"] <= 0.4 * column["table"] + 1
    assert page.evaluate(OVERFLOW) <= 1
    context.close()
