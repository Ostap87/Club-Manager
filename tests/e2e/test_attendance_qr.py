"""QR attendance through the browser: a scanner types the code and Enter on the entrance
device's page, and the page shows who it was and which training.

The device's page is opened in a browser that never signed in. The live server reads the
real clock, so the training of the test is on the schedule around the server's "now",
which the test takes from the ``Date`` header of an answer of the server."""

from __future__ import annotations

from datetime import timedelta
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.conftest import SERVER_ZONE
from tests.e2e.test_attendance import _api
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e


def test_scanner_types_the_code_and_the_device_answers(
    page: Page, browser: Browser, live_server: str
) -> None:
    login(page)
    me = page.request.get("/api/v1/auth/me")
    token = me.json()["csrf_token"]
    now = parsedate_to_datetime(me.headers["date"]).astimezone(ZoneInfo(SERVER_ZONE))
    if now.hour == 23 and now.minute >= 50:
        pytest.skip("a training cannot run over midnight")
    start = max(now - timedelta(minutes=20), now.replace(hour=0, minute=0))
    # The e2e tests share one server: a member club another test made is good enough,
    # and the lists and filters the later tests look at stay as they were.
    clubs = page.request.get("/api/v1/member-clubs").json()
    if not clubs:
        made = page.request.post(
            "/admin/member-clubs",
            form={"name": "Вхідний", "color": "blue", "sort_order": "1", "csrf_token": token},
            max_redirects=0,
        )
        assert made.status in (200, 303), made.status
        clubs = page.request.get("/api/v1/member-clubs").json()
    club_id = clubs[0]["id"]
    athlete = {
        "last_name": "Сканенко",
        "first_name": "Марко",
        "birth_date": "1999-09-09",
        "member_club": club_id,
    }
    athlete_id = str(_api(page, "POST", "/api/v1/athletes", athlete)["id"])
    group = _api(
        page,
        "POST",
        "/api/v1/groups",
        {
            "name": "Вечірня",
            "member_club_id": club_id,
            # A group needs a coach (K1): the signed-in administrator leads it.
            "coach_user_id": page.request.get("/api/v1/auth/me").json()["id"],
        },
    )
    slot = {
        "weekday": now.isoweekday(),
        "starts_at": start.strftime("%H:%M"),
        "ends_at": "23:59",
        "started_on": (now.date() - timedelta(days=7)).isoformat(),
    }
    _api(page, "POST", f"/api/v1/groups/{group['id']}/slots", slot)
    joined = page.request.post(
        f"/api/v1/groups/{group['id']}/members",
        data={"athlete_ids": [athlete_id]},
        headers={"X-CSRF-Token": token},
    )
    assert joined.ok, joined.text()
    device = _api(
        page, "POST", "/api/v1/attendance/devices", {"name": "Рецепція", "member_club_id": club_id}
    )
    code = str(page.request.get(f"/api/v1/attendance/codes/{athlete_id}").json()["code"])

    # The tablet at the door: a browser of its own, nobody signed in.
    context = browser.new_context(base_url=live_server)
    kiosk = context.new_page()
    try:
        kiosk.goto(str(device["url"]))
        expect(kiosk.locator("[data-device-name]")).to_have_text("Рецепція")
        field = kiosk.locator("[data-scan-input]")
        expect(field).to_be_focused()
        result = kiosk.locator("[data-scan-result]")
        expect(result).to_be_hidden()

        # A scanner is a keyboard: it types the digits and presses Enter.
        kiosk.keyboard.type(code)
        kiosk.keyboard.press("Enter")
        expect(result).to_be_visible()
        expect(result).to_have_attribute("data-result", "marked")
        expect(kiosk.locator("[data-scan-name]")).to_have_text("Марко С.")
        expect(kiosk.locator("[data-scan-message]")).to_have_text("Відмічено")
        expect(kiosk.locator("[data-scan-training]")).to_contain_text("Вечірня")
        expect(kiosk.locator("[data-scan-training]")).to_contain_text(start.strftime("%H:%M"))
        # Ready for the next card: the field is empty and has the focus again.
        expect(field).to_have_value("")
        expect(field).to_be_focused()
        expect(kiosk.locator("body")).not_to_contain_text("Сканенко")

        # The same card again: nothing new, and the page says so.
        kiosk.keyboard.type(code)
        kiosk.keyboard.press("Enter")
        expect(result).to_have_attribute("data-result", "already")
        expect(kiosk.locator("[data-scan-message]")).to_contain_text("Уже відмічено о")

        # A queue at the door: the next card (one nobody has) is read while the answer
        # to the last one is still on its way. It waits its turn and is not dropped.
        kiosk.evaluate(
            """([first, second]) => {
                const form = document.querySelector("[data-scan-form]");
                const input = document.querySelector("[data-scan-input]");
                input.value = first;
                form.requestSubmit();
                input.value = second;
                form.requestSubmit();
            }""",
            [code, "1" * 40],
        )
        expect(result).to_have_attribute("data-result", "unknown")
        expect(kiosk.locator("[data-scan-name]")).to_be_hidden()
    finally:
        context.close()

    # The coach's sheet of that training has the mark, with the QR sign.
    page.goto(
        f"/attendance?source=group:{group['id']}&date={now.date().isoformat()}"
        f"&time={start.strftime('%H:%M')}"
    )
    expect(page.locator(f"#a-{athlete_id}")).to_have_attribute("data-status", "present")
    expect(page.locator("[data-qr-mark]")).to_have_count(1)

    # Leave the shared server as it was found: no device, no extra athlete.
    headers = {"X-CSRF-Token": token}
    gone = page.request.delete(f"/api/v1/attendance/devices/{device['id']}", headers=headers)
    assert gone.status == 204, gone.text()
    gone = page.request.delete(f"/api/v1/athletes/{athlete_id}", headers=headers)
    assert gone.status == 204, gone.text()
