"""Groups in a real browser (stage 2, S2.F): the group form submitted with an error shows
the error summary, and its link puts the focus on the field."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e


def _member_club(page: Page, name: str) -> None:
    token = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    made = page.request.post(
        "/admin/member-clubs",
        form={"name": name, "color": "blue", "sort_order": "1", "csrf_token": token},
        max_redirects=0,
    )
    assert made.status in (200, 303), made.status


def test_the_group_form_links_its_errors_to_the_fields(page: Page) -> None:
    login(page)
    page.goto("/schedule/groups/new")
    form = page.locator("[data-group-form]")
    if not form.count():
        # No member club on the server yet. A club made by an earlier test is used
        # otherwise: each club more lengthens the athletes' filter sheet of test_phone.
        _member_club(page, "Груповий")
        page.goto("/schedule/groups/new")
    choose = form.locator("#f-member_club_id option[value='']")
    if choose.count():
        page.select_option("#f-member_club_id", index=1)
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


def test_a_group_without_a_coach_or_a_responsible_person_is_refused(page: Page) -> None:
    """K1: a group needs a coach or a responsible person; the summary links to the coach."""
    login(page)
    page.goto("/schedule/groups/new")
    form = page.locator("[data-group-form]")
    if not form.count():
        _member_club(page, "Груповий")
        page.goto("/schedule/groups/new")
    if form.locator("#f-member_club_id option[value='']").count():
        page.select_option("#f-member_club_id", index=1)
    page.fill("#f-name", "Група без тренера")
    page.select_option("#f-coach_user_id", "")
    # Only the part of the chosen kind of responsible person shows.
    expect(page.locator("#f-responsible_name")).to_be_hidden()
    form.locator("[data-responsible-kind=outside]").check()
    expect(page.locator("#f-responsible_name")).to_be_visible()
    form.locator("[data-responsible-kind=none]").check()
    form.locator("[data-save-bar] button[type=submit]").click()
    expect(page).to_have_url(re.compile(r"/schedule/groups/new$"))
    summary = page.locator("[data-error-summary]")
    expect(summary).to_be_focused()
    link = summary.locator('a[href="#f-coach_user_id"]')
    expect(link).to_have_count(1)
    link.click()
    expect(page.locator("#f-coach_user_id")).to_be_focused()
    expect(page.locator("#f-coach_user_id")).to_have_attribute("aria-invalid", "true")
