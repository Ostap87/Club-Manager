"""Groups in a real browser (stage 2, S2.F): the group form submitted with an error shows
the error summary, and its link puts the focus on the field."""

from __future__ import annotations

import re
from typing import Any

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
    # The responsible person is picked from the club's accounts; nobody is chosen here.
    expect(page.locator("#f-responsible_user_id")).to_have_value("")
    form.locator("[data-save-bar] button[type=submit]").click()
    expect(page).to_have_url(re.compile(r"/schedule/groups/new$"))
    summary = page.locator("[data-error-summary]")
    expect(summary).to_be_focused()
    link = summary.locator('a[href="#f-coach_user_id"]')
    expect(link).to_have_count(1)
    link.click()
    expect(page.locator("#f-coach_user_id")).to_be_focused()
    expect(page.locator("#f-coach_user_id")).to_have_attribute("aria-invalid", "true")


def _api(page: Page, path: str, body: dict[str, Any]) -> dict[str, Any]:
    csrf = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    r = page.request.post(f"/api/v1/{path}", data=body, headers={"X-CSRF-Token": csrf})
    assert r.ok, r.text()
    return dict(r.json())


def _led_group(page: Page, name: str) -> dict[str, Any]:
    # Any club will do; one more is made only when there is none (see the test above).
    if not page.request.get("/api/v1/member-clubs").json():
        _member_club(page, "Груповий")
    home = page.request.get("/api/v1/member-clubs").json()[-1]["id"]
    me = page.request.get("/api/v1/auth/me").json()["id"]
    return _api(page, "groups", {"name": name, "member_club_id": home, "coach_user_id": me})


def test_the_search_of_whom_to_add_keeps_the_ticked_ones(page: Page) -> None:
    login(page)
    group = _led_group(page, "Пошукова група")
    for last in ("Шукана", "Інша", "Третя"):
        person = {"last_name": last, "first_name": "Анна", "birth_date": "1995-03-04"}
        _api(page, "athletes", {**person, "member_club": group["member_club_id"]})
    page.goto(f"/schedule/groups/{group['id']}")
    names = page.locator("#candidates li")
    search = page.locator("#candidates-q")
    before = names.count()
    assert before >= 3
    names.filter(has_text="Інша").get_by_role("checkbox").check()
    search.fill("шукан")
    # The found one and the one ticked before it.
    expect(names).to_have_count(2)
    expect(names.filter(has_text="Інша").get_by_role("checkbox")).to_be_checked()
    names.filter(has_text="Шукана").get_by_role("checkbox").check()
    search.fill("немає")
    expect(page.locator("[data-candidates-note]")).to_contain_text("Нікого не знайдено")
    expect(names).to_have_count(2)
    search.press("Enter")  # does not send the form
    expect(names.locator("input:checked")).to_have_count(2)
    search.fill("")
    expect(names).to_have_count(before)
    expect(names.locator("input:checked")).to_have_count(2)
    page.locator("[data-add-members] button[type=submit]").click()
    page.wait_for_load_state()
    members = page.request.get(f"/api/v1/groups/{group['id']}/members").json()
    assert len(members) == 2


def test_the_quick_filters_of_the_schedule_keep_the_week(page: Page) -> None:
    login(page)
    group = _led_group(page, "Тижнева група")
    slot = {"weekday": 3, "starts_at": "09:00", "ends_at": "10:00", "started_on": "2026-01-05"}
    _api(page, f"groups/{group['id']}/slots", slot)
    page.goto("/schedule?week=2026-02-02")
    cell = page.locator(f"[data-slot='{group['id']}']")
    expect(cell).to_have_count(1)
    page.locator("[data-filter-group=mine] label").last.click()
    expect(page).to_have_url(re.compile(r"week=2026-02-02.*mine=1"))
    expect(cell).to_have_count(1)
    page.get_by_role("link", name="Наступний тиждень").click()
    expect(page).to_have_url(re.compile(r"week=2026-02-09.*mine=1"))
    expect(page.locator("[data-week]")).to_contain_text("09.02.2026")
