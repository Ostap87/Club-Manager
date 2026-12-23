"""Password reset in a real browser: the administrator enters the club's mail, a coach
asks for a link on the sign-in page, sets a new password with it and signs in.

The letter is written to the log in dry run and only the token's hash is stored, so the
test puts the hash of a token it knows into the database, as the link would carry it."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import ADMIN_PASSWORD, ADMIN_USER

pytestmark = pytest.mark.e2e

COACH = "e2e-reset"
OLD = "Old-Coach-Pass-2026"
NEW = "New-Coach-Pass-2027"
TOKEN = "known-token-for-the-e2e-test-0123456789abc"


def _sign_in(page: Page, username: str, password: str) -> None:
    page.goto("/login")
    page.fill("#f-username", username)
    page.fill("#f-password", password)
    page.click("form[action='/login'] button[type=submit]")


def test_forgot_password_link_sets_a_new_password(page: Page, e2e_data: Path) -> None:
    _sign_in(page, ADMIN_USER, ADMIN_PASSWORD)
    expect(page).not_to_have_url(re.compile(r"/login"))
    page.goto("/admin/club-mail")
    page.fill("#f-address", "club@example.com")
    page.fill("#f-password", "abcd efgh ijkl mnop")
    page.click("[data-club-mail-save]")
    expect(page.locator("[data-club-mail-state=on]")).to_be_visible()

    csrf = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    r = page.request.post(
        "/api/v1/admin/users",
        data={"username": COACH, "display_name": "Reset Coach", "role": "coach", "password": OLD},
        headers={"X-CSRF-Token": csrf},
    )
    assert r.status == 201, r.text()
    r = page.request.patch(
        f"/api/v1/admin/users/{r.json()['id']}",
        data={
            "display_name": "Reset Coach",
            "role": "coach",
            "is_active": True,
            "email": "coach@example.com",
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert r.status == 200, r.text()

    page.context.clear_cookies()
    page.goto("/login")
    page.click("[data-forgot-link]")
    expect(page).to_have_url(re.compile(r"/password/forgot$"))
    page.fill("#f-identifier", COACH)
    page.click("form[action='/password/forgot'] button[type=submit]")
    expect(page.locator("[data-reset-sent]")).to_be_visible()

    db = sqlite3.connect(e2e_data / "scm.db")
    try:
        changed = db.execute(
            "UPDATE password_reset SET token_hash = ? WHERE token_hash IS NOT NULL"
            " AND used_at IS NULL AND cancelled_at IS NULL",
            (hashlib.sha256(TOKEN.encode()).hexdigest(),),
        ).rowcount
        db.commit()
    finally:
        db.close()
    assert changed == 1

    page.goto(f"/password/reset/{TOKEN}")
    page.fill("#f-new", NEW)
    page.fill("#f-confirm", NEW)
    page.click(f"form[action='/password/reset/{TOKEN}'] button[type=submit]")
    expect(page).to_have_url(re.compile(r"/login$"))

    page.goto(f"/password/reset/{TOKEN}")  # used: the link no longer works
    expect(page.locator("[data-reset-invalid]")).to_be_visible()

    _sign_in(page, COACH, NEW)
    expect(page).not_to_have_url(re.compile(r"/login"))


def test_administrator_sends_a_link_from_a_phone(page: Page) -> None:
    _sign_in(page, ADMIN_USER, ADMIN_PASSWORD)
    expect(page).not_to_have_url(re.compile(r"/login"))
    page.goto("/admin/club-mail")
    page.fill("#f-address", "club@example.com")
    page.fill("#f-password", "abcd efgh ijkl mnop")
    page.click("[data-club-mail-save]")
    expect(page.locator("[data-club-mail-state=on]")).to_be_visible()
    csrf = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    r = page.request.post(
        "/api/v1/admin/users",
        data={
            "username": "e2e-link",
            "display_name": "Link Coach",
            "role": "coach",
            "password": OLD,
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert r.status == 201, r.text()
    user = f"/admin/users/{r.json()['id']}"

    page.set_viewport_size({"width": 360, "height": 780})
    page.goto(user)
    card = page.locator("[data-reset-link]")
    expect(card.locator("[data-reset-link-problem]")).to_be_visible()  # no address yet
    expect(card.locator("button")).to_have_count(0)
    address = "a-rather-long-address-of-a-coach@mail.club.example.com"
    page.fill("#f-email", address)
    page.click(f"form[action='{user}'] button[type=submit]")
    expect(page).to_have_url(re.compile(r"/admin/users$"))

    page.goto(user)
    expect(card).to_contain_text(address)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    card.locator("button[type=submit]").click()
    expect(page).to_have_url(re.compile(re.escape(user) + "$"))
    expect(page.get_by_text("Посилання для скидання пароля надіслано.")).to_be_visible()

    # A long action name wraps in the change log: no sideways scroll, no text over text.
    page.goto("/admin/audit")
    row = page.locator("[data-action=password_reset_link]").first
    expect(row).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.set_viewport_size({"width": 1280, "height": 900})
    badge = row.locator("[data-audit-badge]").bounding_box()
    what = row.locator("[data-audit-what]").bounding_box()
    assert badge and what and badge["x"] + badge["width"] <= what["x"]


def test_a_new_administrator_gets_a_link_after_the_address_is_confirmed(page: Page) -> None:
    _sign_in(page, ADMIN_USER, ADMIN_PASSWORD)
    expect(page).not_to_have_url(re.compile(r"/login"))
    page.goto("/admin/club-mail")
    page.fill("#f-address", "club@example.com")
    page.fill("#f-password", "abcd efgh ijkl mnop")
    page.click("[data-club-mail-save]")
    expect(page.locator("[data-club-mail-state=on]")).to_be_visible()
    csrf = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    r = page.request.post(
        "/api/v1/admin/users",
        data={
            "username": "e2e-new-admin",
            "display_name": "New Admin",
            "role": "coach",
            "password": OLD,
            "email": "new-admin@example.com",
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert r.status == 201, r.text()
    user = f"/admin/users/{r.json()['id']}"
    save = page.locator(f"form[action='{user}'] button[type=submit]")

    page.set_viewport_size({"width": 360, "height": 780})
    page.goto(user)
    block = page.locator("[data-new-admin]")
    expect(block).to_be_hidden()
    page.select_option("#f-role", "admin")
    expect(block).to_be_visible()
    save.click()  # not confirmed: nothing is saved, the choice stays
    expect(page.locator("#confirmed_email-error")).to_be_visible()
    expect(page.locator("#f-role")).to_have_value("admin")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    block.locator("input[type=checkbox]").check()
    save.click()
    expect(page.get_by_text("людині надіслано посилання")).to_be_visible()
    expect(block).to_have_count(0)
