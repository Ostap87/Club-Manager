"""Attendance through the browser: a day of the past, a tap per athlete, the window with
the phones, the devices of the entrance."""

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


def test_a_tap_stores_the_mark_and_another_takes_it_back(page: Page) -> None:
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
    restriction = {"title": "Розтягнення", "level": "no_training", "until": until}
    _api(page, "POST", f"/api/v1/athletes/{away}/restrictions", restriction)

    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    sheet = f"/attendance?club={club_id}"
    page.goto(sheet)
    expect(page.locator("[data-row]")).to_have_count(2)
    expect(page.locator("[data-athlete-flag]")).to_have_count(1)
    expect(page.locator("[data-row][data-status='']")).to_have_count(2)  # nobody by default
    expect(page.locator("[data-sheet-note]")).to_be_hidden()
    page.locator(f"#m-present-{here}").click()
    page.locator(f"#m-absent-{away}").click()
    expect(page.locator(f"#a-{here}")).to_have_attribute("data-status", "present")
    expect(page.locator(f"#a-{away}")).to_have_attribute("data-status", "absent")
    expect(page.locator("[data-count-present]")).to_have_text("1")
    expect(page.locator("[data-sheet-note]")).to_be_visible()

    page.reload()
    expect(page.locator(f"#m-present-{here}")).to_have_attribute("aria-pressed", "true")
    expect(page.locator(f"#m-absent-{away}")).to_have_attribute("aria-pressed", "true")
    page.locator(f"#m-absent-{away}").click()
    expect(page.locator(f"#a-{away}")).to_have_attribute("data-status", "")
    expect(page.locator("[data-count-unmarked]")).to_have_text("1")
    # The buttons for the rest are back without a reload; whoever may not train is named.
    expect(page.locator("[data-rest=absent]")).to_be_visible()
    expect(page.locator("[data-rest=present]")).to_be_hidden()
    expect(page.locator(f"[data-left='{away}']")).to_contain_text("Відвідувач")
    page.locator(f"#m-present-{here}").click()
    expect(page.locator("[data-rest=present]")).to_be_visible()
    page.locator("[data-rest=absent]").click()
    expect(page.locator(f"#a-{here}")).to_have_attribute("data-status", "absent")
    expect(page.locator(f"#a-{away}")).to_have_attribute("data-status", "excused")
    expect(page.locator("[data-toasts]")).to_contain_text("Поважна причина")
    assert errors == []


def test_the_rest_asks_before_a_second_present_of_the_day(page: Page) -> None:
    """Whoever is present on another sheet of the day is named in the row, left out by
    «Решта присутні» and marked only when the coach ticks the box."""
    login(page)
    token = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    made = page.request.post(
        "/admin/member-clubs",
        form={"name": "Подвійний", "color": "blue", "sort_order": "3", "csrf_token": token},
        max_redirects=0,
    )
    assert made.status in (200, 303), made.status
    clubs = page.request.get("/api/v1/member-clubs").json()
    club_id = next(c["id"] for c in clubs if c["name"] == "Подвійний")
    discipline = str(page.request.get("/api/v1/disciplines").json()[0]["id"])
    ids = []
    for first in ("Двічі", "Раз"):
        body = {
            "last_name": "Подвійна",
            "first_name": first,
            "birth_date": "1999-09-09",
            "member_club": club_id,
            "disciplines": [discipline],
        }
        ids.append(str(_api(page, "POST", "/api/v1/athletes", body)["id"]))
    twice, once = ids
    # Another sheet of today: the list of the discipline.
    mark = {
        "day": server_day().isoformat(),
        "club": club_id,
        "discipline": discipline,
        "athlete_id": twice,
        "status": "present",
    }
    _api(page, "POST", "/api/v1/attendance/marks", mark)

    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"/attendance?club={club_id}")
    expect(page.locator(f"#a-{twice} [data-elsewhere]")).to_contain_text("Подвійний")
    expect(page.locator(f"#a-{once} [data-elsewhere]")).to_have_count(0)
    expect(page.locator("[data-rest-ask]")).to_be_visible()
    expect(page.locator(f"[data-left='{twice}']")).to_be_visible()
    page.locator("[data-rest=present]").click()
    expect(page.locator(f"#a-{once}")).to_have_attribute("data-status", "present")
    expect(page.locator(f"#a-{twice}")).to_have_attribute("data-status", "")
    expect(page.locator("[data-rest=present]")).to_be_hidden()
    page.locator("[data-rest-twice]").check()
    expect(page.locator("[data-rest=present]")).to_be_visible()
    expect(page.locator(f"[data-left='{twice}']")).to_be_hidden()
    page.locator("[data-rest=present]").click()
    expect(page.locator(f"#a-{twice}")).to_have_attribute("data-status", "present")
    expect(page.locator("[data-rest-ask]")).to_be_hidden()
    assert errors == []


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

    # A parent's number, for the window of the name.
    contact = {"parents": [{"name": "Вигадана", "relation": "mother", "phone": "+380500000001"}]}
    _api(page, "PATCH", f"/api/v1/athletes/{ids[7]}", contact)

    # Last week's training: the other day, picked by the arrow and the date.
    page.goto("/attendance/day")
    # fill() sends the change itself: one more by hand would open the page twice, and the
    # second opening would stop the next goto().
    week_ago = (today - timedelta(days=7)).isoformat()
    page.fill("#sel-date", week_ago)
    page.wait_for_url(f"**/attendance/day?date={week_ago}")
    page.goto("/attendance/day?date=" + today.isoformat())
    page.locator("[data-training]", has_text="Телефонна").tap()
    expect(page.locator("li[data-row]")).to_have_count(12)

    # The search box narrows the list (any order of words) and stays after a mark.
    page.fill("#att-q", "тест мобільний07")
    expect(page.locator("li[data-row]:visible")).to_have_count(1)
    page.locator(f"#m-absent-{ids[7]}").tap()
    expect(page.locator(f"#a-{ids[7]}")).to_have_attribute("data-status", "absent")
    expect(page.locator("li[data-row]:visible")).to_have_count(1)

    # The name opens the window: whom to call and the way to the card.
    page.locator(f"#a-{ids[7]} [data-athlete-quick]").tap()
    window = page.locator("#athlete-quick")
    expect(window).to_be_visible()
    expect(window.locator("a.btn-primary[href='tel:+380500000001']")).to_be_visible()
    expect(window).to_contain_text("Мати: Вигадана")
    window.locator("[method=dialog] button").tap()
    expect(window).to_be_hidden()
    expect(window.locator("a")).to_have_count(0)  # nobody's number stays in the page
    page.fill("#att-q", "")
    expect(page.locator("li[data-row]:visible")).to_have_count(12)

    # A mark that does not reach the server is told and is not shown as made.
    page.route("**/mark", lambda route: route.abort())
    page.locator(f"#m-excused-{ids[3]}").tap()
    expect(page.locator("[data-toasts]")).to_contain_text("зв")
    expect(page.locator(f"#a-{ids[3]}")).to_have_attribute("data-status", "")
    page.unroute("**/mark")
    page.locator(f"#m-excused-{ids[3]}").tap()
    expect(page.locator(f"#a-{ids[3]}")).to_have_attribute("data-status", "excused")
    page.locator("[data-rest=present]").tap()
    expect(page.locator("li[data-row][data-status=present]")).to_have_count(10)

    page.goto("/attendance/day?date=" + today.isoformat())
    expect(page.locator("[data-training]", has_text="Телефонна")).to_contain_text("10 / 12")

    # Whoever left the group is on the list by the mark only: taken back, the row goes.
    page.locator("[data-training]", has_text="Телефонна").tap()
    page.route("**/mark", lambda route: route.fulfill(status=200, body=""))
    page.locator(f"#m-absent-{ids[7]}").tap()
    expect(page.locator("li[data-row]")).to_have_count(11)
    expect(page.locator("[data-count-all]")).to_have_text("11")
    page.unroute("**/mark")
    context.close()


def test_a_day_typed_on_a_keyboard_opens_when_it_is_whole(page: Page) -> None:
    """Every digit makes a whole date and sends a change: the page may not leave after
    the first one. A day picked without the keyboard opens at once."""
    login(page)
    if not page.request.get("/api/v1/member-clubs").json():
        token = page.request.get("/api/v1/auth/me").json()["csrf_token"]
        made = page.request.post(
            "/admin/member-clubs",
            form={"name": "Клавіатурний", "color": "blue", "sort_order": "1", "csrf_token": token},
            max_redirects=0,
        )
        assert made.status in (200, 303), made.status
    start = "/attendance/day?date=2026-03-05"
    opened: list[str] = []
    page.on("request", lambda r: opened.append(r.url) if r.is_navigation_request() else None)
    for finish in ("Enter", "button"):
        page.goto(start)
        show = page.locator("[data-day-show]")
        expect(show).to_be_hidden()
        opened.clear()
        page.locator("#sel-date").focus()
        page.keyboard.type("11112025", delay=60)  # the same digits in any order of day and month
        expect(page.locator("#sel-date")).to_have_value("2025-11-11")
        assert opened == []
        expect(show).to_be_visible()
        if finish == "Enter":
            page.keyboard.press("Enter")
        else:
            show.click()
        page.wait_for_url("**/attendance/day?date=2025-11-11")
        assert len(opened) == 1, opened
    page.fill("#sel-date", "2026-03-04")  # as the calendar does: no key pressed
    page.wait_for_url("**/attendance/day?date=2026-03-04")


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
