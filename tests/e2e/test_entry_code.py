"""The code for the entrance on a phone: a tap beside the club's mark shows it on the whole
screen, the entrance device reads it, and the phone says so and folds it by itself."""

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

PASSWORD = "Entry-code-pass-123456"


def test_the_code_folds_itself_once_it_is_read(
    page: Page, browser: Browser, live_server: str
) -> None:
    login(page)
    me = page.request.get("/api/v1/auth/me")
    token = me.json()["csrf_token"]
    now = parsedate_to_datetime(me.headers["date"]).astimezone(ZoneInfo(SERVER_ZONE))
    if now.hour == 23 and now.minute >= 50:
        pytest.skip("a training cannot run over midnight")
    start = max(now - timedelta(minutes=20), now.replace(hour=0, minute=0))
    page.request.post(
        "/admin/member-clubs",
        form={"name": "Прохідний", "color": "blue", "sort_order": "7", "csrf_token": token},
        max_redirects=0,
    )
    clubs = page.request.get("/api/v1/member-clubs").json()
    club_id = next(c["id"] for c in clubs if c["name"] == "Прохідний")
    athlete_id = str(
        _api(
            page,
            "POST",
            "/api/v1/athletes",
            {
                "last_name": "Вхідченко",
                "first_name": "Данило",
                "birth_date": "1999-09-09",
                "member_club": club_id,
            },
        )["id"]
    )
    group = _api(
        page,
        "POST",
        "/api/v1/groups",
        {"name": "Прохідна", "member_club_id": club_id, "coach_user_id": me.json()["id"]},
    )
    _api(
        page,
        "POST",
        f"/api/v1/groups/{group['id']}/slots",
        {
            "weekday": now.isoweekday(),
            "starts_at": start.strftime("%H:%M"),
            "ends_at": "23:59",
            "started_on": (now.date() - timedelta(days=7)).isoformat(),
        },
    )
    headers = {"X-CSRF-Token": token}
    joined = page.request.post(
        f"/api/v1/groups/{group['id']}/members",
        data={"athlete_ids": [athlete_id]},
        headers=headers,
    )
    assert joined.ok, joined.text()
    device = _api(
        page, "POST", "/api/v1/attendance/devices", {"name": "Двері", "member_club_id": club_id}
    )
    invitation = _api(
        page,
        "POST",
        f"/api/v1/athletes/{athlete_id}/account/invitations",
        {"relation": "self", "display_name": "Данило"},
    )

    context = browser.new_context(
        base_url=live_server,
        viewport={"width": 360, "height": 740},
        is_mobile=True,
        has_touch=True,
    )
    try:
        phone = context.new_page()
        phone.goto(str(invitation["url"]))
        phone.fill("[name=display_name]", "Данило")
        phone.fill("[name=username]", "e2e.entry")
        phone.fill("[name=password]", PASSWORD)
        phone.fill("[name=password2]", PASSWORD)
        phone.locator("form button[type=submit]").first.click()
        phone.goto("/my")
        phone.goto("/my/messages")  # not only on the first page

        button = phone.locator(".topbar [data-entry-code-open]")
        mark = phone.locator(".topbar-brand").bounding_box()
        box = button.bounding_box()
        assert mark is not None and box is not None
        assert 0 <= box["x"] - (mark["x"] + mark["width"]) <= 16  # right beside the mark
        assert box["width"] >= 44 and box["height"] >= 44

        dialog = phone.locator("[data-entry-code]")
        expect(dialog).to_be_hidden()
        button.tap()
        expect(dialog).to_be_visible()
        whole = dialog.bounding_box()
        assert whole is not None and (whole["width"], whole["height"]) == (360, 740)
        shown = dialog.locator("[data-attendance-code]")
        picture = shown.bounding_box()
        assert picture is not None and picture["width"] >= 280

        # All of the code is on the screen of a small phone and of one turned on its side.
        for width, height in ((320, 568), (740, 360), (360, 740)):
            phone.set_viewport_size({"width": width, "height": height})
            picture = shown.bounding_box()
            assert picture is not None
            assert picture["y"] >= 0 and picture["y"] + picture["height"] <= height
            assert picture["x"] >= 0 and picture["x"] + picture["width"] <= width

        # A tap on the code folds it, and it opens again.
        shown.tap()
        expect(dialog).to_be_hidden()
        button.tap()
        expect(dialog).to_be_visible()

        code = shown.get_attribute("data-attendance-code")
        read = page.request.post(f"{device['url']}/scan", data={"code": code})
        assert read.ok and read.json()["result"] == "marked", read.text()
        expect(dialog.locator("[data-entry-code-message]")).to_have_text("Відмічено")
        expect(dialog.locator("[data-entry-code-training]")).to_contain_text("Прохідна")
        expect(dialog).to_be_hidden(timeout=8000)

        # Opened again: yesterday's news, or that of a minute ago, does not fold it.
        button.tap()
        phone.wait_for_timeout(3500)
        expect(dialog).to_be_visible()
        expect(dialog.locator("[data-entry-code-result]")).to_be_hidden()
    finally:
        context.close()

    # Leave the shared server as it was found.
    for path in (f"attendance/devices/{device['id']}", f"athletes/{athlete_id}"):
        gone = page.request.delete(f"/api/v1/{path}", headers=headers)
        assert gone.status == 204, gone.text()
