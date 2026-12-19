"""A coach writes to the administrator in a real browser: an empty text shows the error
summary, a filled one the success notice. The club's mail is a dry run (SCM_ENV=dev),
so nothing leaves the machine."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import ADMIN_PASSWORD, ADMIN_USER

pytestmark = pytest.mark.e2e

COACH = "e2e-writer"
PASSWORD = "Writer-Coach-Pass-2026"


def _sign_in(page: Page, username: str, password: str) -> None:
    page.goto("/login")
    page.fill("#f-username", username)
    page.fill("#f-password", password)
    page.click("form[action='/login'] button[type=submit]")
    expect(page).not_to_have_url(re.compile(r"/login"))


def test_a_coach_writes_to_the_administrator(page: Page, e2e_data: Path) -> None:
    db = sqlite3.connect(e2e_data / "scm.db")
    try:
        db.execute(
            "UPDATE user SET email = ? WHERE username = ?", ("owner@example.org", ADMIN_USER)
        )
        db.commit()
    finally:
        db.close()
    _sign_in(page, ADMIN_USER, ADMIN_PASSWORD)
    page.goto("/admin/club-mail")
    page.fill("#f-address", "club@example.com")
    page.fill("#f-password", "abcd efgh ijkl mnop")
    page.click("[data-club-mail-save]")
    expect(page.locator("[data-club-mail-state=on]")).to_be_visible()
    csrf = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    r = page.request.post(
        "/api/v1/admin/users",
        data={
            "username": COACH,
            "display_name": "Writer Coach",
            "role": "coach",
            "password": PASSWORD,
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert r.status == 201, r.text()
    db = sqlite3.connect(e2e_data / "scm.db")
    try:  # the temporary password needs no change in this test
        db.execute("UPDATE user SET must_change_password = 0 WHERE username = ?", (COACH,))
        db.commit()
    finally:
        db.close()

    page.context.clear_cookies()
    _sign_in(page, COACH, PASSWORD)
    page.goto("/contact-admin")
    page.locator("[data-admin-contact-send]").click()
    summary = page.locator("[data-error-summary]")
    expect(summary).to_be_visible()
    summary.locator("a[data-error-link=text]").click()
    expect(page.locator("#f-text")).to_be_focused()

    page.fill("#f-subject", "Доступ")
    page.fill("#f-text", "Прошу відкрити звіти.")
    page.locator("[data-admin-contact-send]").click()
    expect(page).to_have_url(re.compile(r"/contact-admin$"))
    expect(page.get_by_text("Лист адміністратору успішно надіслано.")).to_be_visible()
    expect(page.locator("[data-error-summary]")).to_have_count(0)
    assert "owner@example.org" not in page.content()
