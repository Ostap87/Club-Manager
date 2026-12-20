"""Attendance through the browser: untick an athlete, save, and the mark is stored.

The checkbox used to lose its change handler (its attributes ran together in the rendered
HTML), so unticking a present athlete saved "present" anyway.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.conftest import server_day
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e


def _api(page: Page, method: str, url: str, body: dict[str, object]) -> dict[str, object]:
    token = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    r = page.request.fetch(url, method=method, data=body, headers={"X-CSRF-Token": token})
    assert r.ok, (url, r.status, r.text())
    return dict(r.json())


def test_untick_and_save_stores_the_mark(page: Page) -> None:
    login(page)
    token = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    made = page.request.post(
        "/admin/member-clubs",
        form={"name": "Відвідувальний", "color": "blue", "sort_order": "1", "csrf_token": token},
        max_redirects=0,
    )
    assert made.status in (200, 303), made.status
    clubs = page.request.get("/api/v1/member-clubs").json()
    club_id = next(c["id"] for c in clubs if c["name"] == "Відвідувальний")
    ids = []
    for first in ("Присутній", "Відсутній"):
        body = {
            "last_name": "Відвідувач",
            "first_name": first,
            "birth_date": "1999-09-09",
            "member_club": club_id,
        }
        ids.append(str(_api(page, "POST", "/api/v1/athletes", body)["id"]))
    here, away = ids
    # A restriction shows as a warning next to the name on the sheet.
    until = (server_day() + timedelta(days=7)).isoformat()
    restriction = {"title": "Розтягнення", "level": "limited", "until": until}
    _api(page, "POST", f"/api/v1/athletes/{away}/restrictions", restriction)

    page.goto(f"/attendance?club={club_id}")
    expect(page.locator("[data-row]")).to_have_count(2)
    expect(page.locator("[data-athlete-flag]")).to_have_count(1)
    expect(page.locator(f"#m-{here}")).to_be_checked()
    page.locator(f"#m-{away}").uncheck()
    expect(page.locator(f"input[name='mark.{away}']")).to_have_value("absent")
    page.locator("#att-sheet button[type=submit]").click()
    page.wait_for_load_state("networkidle")

    page.goto(f"/attendance?club={club_id}")
    expect(page.locator(f"#m-{here}")).to_be_checked()
    expect(page.locator(f"#m-{away}")).not_to_be_checked()
    expect(page.locator(f"input[name='mark.{away}']")).to_have_value("absent")


PHONE = {"width": 390, "height": 844}


def test_marking_from_a_phone(browser: Browser, base_url: str) -> None:
    """The way a coach marks in the gym: today's training, a tap per athlete, save."""
    context = browser.new_context(
        base_url=base_url, viewport=PHONE, is_mobile=True, has_touch=True, locale="uk-UA"
    )
    page = context.new_page()
    login(page)
    token = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    made = page.request.post(
        "/admin/member-clubs",
        form={"name": "Телефонний", "color": "teal", "sort_order": "2", "csrf_token": token},
        max_redirects=0,
    )
    assert made.status in (200, 303), made.status
    clubs = page.request.get("/api/v1/member-clubs").json()
    club_id = next(c["id"] for c in clubs if c["name"] == "Телефонний")
    ids = []
    for n in range(12):  # long enough for the search box
        body = {
            "last_name": f"Мобільний{n:02d}",
            "first_name": "Тест",
            "birth_date": "1999-09-09",
            "member_club": club_id,
        }
        ids.append(str(_api(page, "POST", "/api/v1/athletes", body)["id"]))
    group = _api(
        page,
        "POST",
        "/api/v1/groups",
        {
            "name": "Телефонна",
            "member_club_id": club_id,
            # A group needs a coach (K1): the signed-in administrator leads it.
            "coach_user_id": page.request.get("/api/v1/auth/me").json()["id"],
        },
    )
    added = page.request.post(  # answers with a list, not an object
        f"/api/v1/groups/{group['id']}/members",
        data={"athlete_ids": ids},
        headers={"X-CSRF-Token": token},
    )
    assert added.ok, added.text()
    today = server_day()
    slot = {
        "weekday": today.isoweekday(),
        "starts_at": "07:00",
        "ends_at": "08:00",
        "started_on": (today - timedelta(days=7)).isoformat(),
    }
    _api(page, "POST", f"/api/v1/groups/{group['id']}/slots", slot)

    # Today's training is one tap away.
    page.goto("/attendance")
    page.locator("[data-training]", has_text="Телефонна").tap()
    expect(page.locator("li[data-row]")).to_have_count(12)
    # The choice is folded into one line; the save bar is on the screen without scrolling.
    expect(page.locator("[data-pick-summary]")).to_be_visible()
    expect(page.locator("#sel-date")).not_to_be_visible()
    expect(page.locator("[data-save-bar]")).to_be_in_viewport()
    expect(page.locator("[data-unsaved]")).not_to_be_visible()

    # The search box narrows the list (any order of words); a tap on the row's name
    # unticks the athlete.
    page.fill("#att-q", "тест мобільний07")
    expect(page.locator("li[data-row]:visible")).to_have_count(1)
    page.locator(f"label[for='m-{ids[7]}']").tap()
    expect(page.locator(f"input[name='mark.{ids[7]}']")).to_have_value("absent")
    page.fill("#att-q", "")
    expect(page.locator("li[data-row]:visible")).to_have_count(12)
    page.locator(f"li[data-row]:has(#m-{ids[3]}) .excuse").tap()
    expect(page.locator(f"input[name='mark.{ids[3]}']")).to_have_value("excused")
    expect(page.locator("[data-unsaved]")).to_be_visible()
    expect(page.locator("[data-save-bar]")).to_contain_text("10 / 12")

    # A save that does not reach the server leaves the marks unsaved, and says so.
    page.route("**/attendance", lambda route: route.abort())
    page.locator("[data-save-bar] button[type=submit]").tap()
    expect(page.locator("[data-toasts]")).to_contain_text("зв")
    expect(page.locator("[data-unsaved]")).to_be_visible()
    page.unroute("**/attendance")

    page.locator("[data-save-bar] button[type=submit]").tap()
    # The saved sheet is swapped in: it knows its session and starts clean.
    expect(page.locator("#att-sheet input[name=session_id]")).to_have_count(1)
    expect(page.locator("[data-unsaved]")).not_to_be_visible()
    expect(page.locator(f"input[name='mark.{ids[7]}']")).to_have_value("absent")

    # Saved: the shortcut shows the count, and the sheet reopens with the marks.
    page.goto("/attendance")
    expect(page.locator("[data-training]", has_text="Телефонна")).to_contain_text("10 / 12")
    page.locator("[data-training]", has_text="Телефонна").tap()
    expect(page.locator(f"#m-{ids[7]}")).not_to_be_checked()
    expect(page.locator(f"input[name='mark.{ids[3]}']")).to_have_value("excused")
    expect(page.locator(f"#m-{ids[0]}")).to_be_checked()
    context.close()


def test_a_refused_device_shows_the_error_summary_and_its_link_focuses_the_field(
    page: Page,
) -> None:
    """The new device form follows the shared form style: a refused form comes back with
    the error summary on top, focused, and its link puts the focus on the field."""
    login(page)
    if not page.request.get("/api/v1/member-clubs").json():
        token = page.request.get("/api/v1/auth/me").json()["csrf_token"]
        made = page.request.post(
            "/admin/member-clubs",
            form={"name": "Пристроєвий", "color": "blue", "sort_order": "1", "csrf_token": token},
            max_redirects=0,
        )
        assert made.status in (200, 303), made.status
    page.goto("/admin/attendance-devices")
    form = page.locator("[data-device-new]")
    expect(form.locator("label[for=f-name] [data-required-mark]")).to_have_count(1)
    # Spaces pass the browser's own check; the server refuses an empty name.
    page.fill("#f-name", "   ")
    club = page.locator("#f-member_club_id")
    if club.locator("option").count() > 1:
        club.select_option(index=1)
    form.locator("button[type=submit]").click()
    summary = page.locator("[data-error-summary]")
    expect(summary).to_be_focused()
    expect(page.locator("#f-name")).to_have_attribute("aria-invalid", "true")
    expect(page.locator("#name-error")).to_be_visible()
    link = summary.locator('a[href="#f-name"]')
    expect(link).to_have_count(1)
    link.click()
    expect(page.locator("#f-name")).to_be_focused()
