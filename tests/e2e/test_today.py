"""The coach's page "Today" on a phone: open a training, tap the athletes, done."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.conftest import server_day
from tests.e2e.test_attendance import _api
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

COACH = "e2e.today"
TEMPORARY = "Hrushka-Vulyk-Sosna-731"
PASSWORD = "Vulyk-Kavun-Sosna-731"
GROUP = "Загальнорозвивальна-найпідготовчовигадана група"
LONG = "Довгопрізвищенко-Найдовшевигаданська"


def _sideways(page: Page) -> int:
    """How many pixels the page can be scrolled to the right."""
    return int(
        page.evaluate(
            "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
        )
    )


def _prepare(page: Page) -> list[str]:
    """A coach with a group of six that trains today; the ids of its athletes."""
    login(page)
    token = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    headers = {"X-CSRF-Token": token}
    made = _api(
        page,
        "POST",
        "/api/v1/admin/users",
        {
            "username": COACH,
            "display_name": "Тренер Екрана",
            "role": "coach",
            "password": TEMPORARY,
        },
    )
    coach = str(made["id"])
    form = {"name": "Сьогоднішній", "color": "teal", "sort_order": "5", "csrf_token": token}
    page.request.post("/admin/member-clubs", form={**form, "coaches": coach}, max_redirects=0)
    clubs = page.request.get("/api/v1/member-clubs").json()
    club = next(c["id"] for c in clubs if c["name"] == "Сьогоднішній")
    levels = {"athlete.core": "read", "training.group": "read", "attendance": "write"}
    levels |= {"private_training": "write", "broadcast": "write"}
    for resource, level in {**levels, "medical": "none", "membership.payment": "none"}.items():
        r = page.request.put(
            "/api/v1/admin/permissions",
            data={"user_id": coach, "resource": resource, "level": level},
            headers=headers,
        )
        assert r.ok, r.text()
    ids = []
    for n in range(6):
        body: dict[str, Any] = {
            "last_name": LONG if n == 0 else f"Екранний{n}",
            "first_name": "Олександра" if n == 0 else "Тест",
            "birth_date": "1999-09-09",
            "member_club": club,
        }
        ids.append(str(_api(page, "POST", "/api/v1/athletes", body)["id"]))
    group = _api(
        page,
        "POST",
        "/api/v1/groups",
        {"name": GROUP, "member_club_id": club, "coach_user_id": coach},
    )
    page.request.post(
        f"/api/v1/groups/{group['id']}/members", data={"athlete_ids": ids}, headers=headers
    )
    today = server_day()
    slot: dict[str, object] = {
        "weekday": today.isoweekday(),
        "starts_at": "18:00",
        "ends_at": "19:30",
        "started_on": (today - timedelta(days=7)).isoformat(),
    }
    _api(page, "POST", f"/api/v1/groups/{group['id']}/slots", slot)
    private: dict[str, Any] = {
        "coach_user_id": coach,
        "held_on": today.isoformat(),
        "starts_at": "07:30",
        "athlete_ids": ids[:2],
        "place": "Малий зал",
    }
    _api(page, "POST", "/api/v1/private-trainings", private)
    # A second hour of the same group, in a place with a word too long for the screen.
    late = {"starts_at": "20:00", "ends_at": "21:00", "place": "Спортзал" * 7}
    _api(page, "POST", f"/api/v1/groups/{group['id']}/slots", slot | late)
    return ids


def test_a_coach_marks_five_athletes_on_a_phone(browser: Browser, base_url: str) -> None:
    admin = browser.new_context(base_url=base_url, locale="uk-UA")
    ids = _prepare(admin.new_page())
    admin.close()

    phone = browser.new_context(
        base_url=base_url,
        viewport={"width": 390, "height": 844},
        is_mobile=True,
        has_touch=True,
        locale="uk-UA",
    )
    page = phone.new_page()
    page.goto("/login")
    page.fill("#f-username", COACH)
    page.fill("#f-password", TEMPORARY)
    page.click("button[type=submit]")
    page.fill("input[name=current_password]", TEMPORARY)  # the first sign-in
    page.fill("input[name=new_password]", PASSWORD)
    page.fill("input[name=confirm_password]", PASSWORD)
    page.locator("form:has(input[name=new_password]) button[type=submit]").click()
    page.wait_for_load_state("networkidle")

    # "/" is the coach's day.
    page.goto("/")
    assert page.url.endswith("/today"), page.url
    assert _sideways(page) == 0
    page.locator("[data-training]", has_text=GROUP).first.tap()
    rows = page.locator("[data-row]")
    expect(rows).to_have_count(6)
    assert _sideways(page) == 0

    # One tap each, faster than the server answers.
    for i in ids[:5]:
        page.locator(f"#m-present-{i}").tap()
    expect(page.locator("[data-row][data-status=present]")).to_have_count(5, timeout=20000)
    expect(page.locator("[data-count-present]")).to_have_text("5")
    # Another button changes the mark.
    page.locator(f"#m-absent-{ids[4]}").tap()
    expect(page.locator(f"#a-{ids[4]}")).to_have_attribute("data-status", "absent")
    page.locator(f"#m-excused-{ids[5]}").tap()
    expect(page.locator(f"#a-{ids[5]}")).to_have_attribute("data-status", "excused")
    expect(page.locator("[data-sheet-rest]")).to_be_hidden()  # nobody is left

    # A refusal is told, not swallowed: here the server says the training is gone.
    page.route("**/today/mark", lambda route: route.fulfill(status=404, body="gone"))
    page.locator(f"#m-absent-{ids[0]}").tap()
    expect(page.locator("[data-toasts]")).to_contain_text("Відмітку не записано")
    expect(page.locator(f"#a-{ids[0]}")).to_have_attribute("data-status", "present")
    page.unroute("**/today/mark")

    # A failure of anything else on the page is not told as a lost mark.
    told = page.locator("[data-toasts]").get_by_text("Відмітку не записано")
    before = told.count()
    page.route("**/today/other", lambda route: route.fulfill(status=500, body="broken"))
    page.evaluate("() => htmx.ajax('GET', '/today/other', {swap: 'none'}).catch(() => 0)")
    page.wait_for_timeout(300)
    assert told.count() <= before

    # From the keyboard: the focus stays on the row that was marked.
    page.locator(f"#m-present-{ids[4]}").press("Enter")
    expect(page.locator(f"#a-{ids[4]}")).to_have_attribute("data-status", "present")
    expect(page.locator(f"#m-present-{ids[4]}")).to_be_focused()
    page.locator(f"#m-absent-{ids[4]}").tap()
    expect(page.locator(f"#a-{ids[4]}")).to_have_attribute("data-status", "absent")

    page.reload()
    expect(page.locator("[data-count-present]")).to_have_text("4")
    # No right to certificates: no word of them on the coach's list.
    expect(page.locator("[data-athlete-flag]")).to_have_count(0)

    # The narrowest phone: nothing to scroll sideways, the long name whole.
    for width in (360, 320):
        page.set_viewport_size({"width": width, "height": 740})
        assert _sideways(page) == 0
    name = page.locator(f"#a-{ids[0]} [data-row-name]")
    expect(name).to_contain_text(LONG)
    assert name.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    # Wrapped between the words (a hyphen is such a place), never inside one.
    broken = """e => {
      const text = e.firstChild, words = [...text.data.matchAll(/[^\\s-]+/g)];
      return words.filter(w => {
        const r = document.createRange();
        r.setStart(text, w.index); r.setEnd(text, w.index + w[0].length);
        return new Set([...r.getClientRects()].map(b => Math.round(b.top))).size > 1;
      }).map(w => w[0]);
    }"""
    assert name.evaluate(broken) == []
    page.locator("[data-sheet-action=scan]").click()
    page.wait_for_url("**/today/scan?*")
    assert _sideways(page) == 0
    page.go_back()
    page.locator("[data-sheet-action=broadcast]").click()
    page.wait_for_url("**/broadcasts/new?group=*")
    assert _sideways(page) == 0

    # The private training stands first, with its athletes, and is marked on its own page.
    page.goto("/today")
    assert _sideways(page) == 0
    private = page.locator("[data-today-extra]")
    expect(private).to_contain_text(LONG)
    expect(private).to_have_attribute("data-status", "planned")
    private.click()
    page.locator("button[name=status][value=held]").click()
    page.wait_for_load_state("networkidle")
    page.goto("/today")
    expect(page.locator("[data-today-extra]")).to_have_attribute("data-status", "held")

    # "The rest" pressed while a mark is still on its way: it waits, and nothing is lost.
    page.locator("[data-training]", has_text="20:00").tap()
    page.wait_for_url("**/today/training?*")
    assert _sideways(page) == 0
    slow = {"offline": False, "latency": 800, "downloadThroughput": -1, "uploadThroughput": -1}
    network = phone.new_cdp_session(page)
    network.send("Network.enable")
    network.send("Network.emulateNetworkConditions", slow)
    # Four of them were present at the first training of the day: the second "present"
    # is the coach's to confirm, or «Решта присутні» would leave them out.
    expect(page.locator("[data-elsewhere]")).to_have_count(4)
    page.locator("[data-rest-twice]").check()
    page.locator(f"#m-excused-{ids[1]}").tap()
    page.locator("[data-sheet-rest] button[value=present]").tap()
    present = page.locator("[data-row][data-status=present]")
    expect(present).to_have_count(5, timeout=20000)
    expect(page.locator(f"#a-{ids[1]}")).to_have_attribute("data-status", "excused")
    phone.close()
