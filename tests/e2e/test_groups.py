"""Groups in a real browser (stage 2, S2.F): the group form submitted with an error shows
the error summary, and its link puts the focus on the field."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e


def _member_club(page: Page, name: str) -> str:
    token = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    made = page.request.post(
        "/admin/member-clubs",
        form={"name": name, "color": "green", "sort_order": "1", "csrf_token": token},
        max_redirects=0,
    )
    assert made.status in (200, 303), made.status
    clubs = page.request.get("/api/v1/member-clubs").json()
    return str(next(c["id"] for c in clubs if c["name"] == name))


def test_the_group_form_links_its_errors_to_the_fields(page: Page) -> None:
    login(page)
    club_id = _member_club(page, "Груповий")
    page.goto("/schedule/groups/new")
    form = page.locator("[data-group-form]")
    if form.locator("#f-member_club_id option[value='']").count():
        page.select_option("#f-member_club_id", club_id)
    page.fill("#f-name", "Помилкова група")
    page.fill("#f-capacity", "5000")  # more places than a group may have
    form.locator("[data-save-bar] button[type=submit]").click()
    expect(page).to_have_url(re.compile(r"/schedule/groups/new$"))
    summary = page.locator("[data-error-summary]")
    expect(summary).to_be_focused()
    link = summary.locator('a[href="#f-capacity"]')
    expect(link).to_have_count(1)
    expect(page.locator("#f-capacity")).to_have_attribute("aria-invalid", "true")
    link.click()
    expect(page.locator("#f-capacity")).to_be_focused()
    # The required field says so with the star of the shared label.
    expect(page.locator("label[for=f-name] [data-required-mark]")).to_have_count(1)
