"""Attendance through the browser: untick an athlete, save, and the mark is stored.

The checkbox used to lose its change handler (its attributes ran together in the rendered
HTML), so unticking a present athlete saved "present" anyway.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from playwright.sync_api import Page, expect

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
    until = (date.today() + timedelta(days=7)).isoformat()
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
