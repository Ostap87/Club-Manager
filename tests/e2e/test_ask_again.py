"""A session left open is asked who it is before the key of the backups, old records and
files with the data of many people; what was typed stays on the page."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.conftest import ADMIN_PASSWORD
from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e

KEY_PAGE = "/admin/backups/encryption"
OVERFLOW = "document.documentElement.scrollWidth - document.documentElement.clientWidth"


def _stale(data: Path) -> None:
    with sqlite3.connect(data / "scm.db") as c:
        c.execute("UPDATE user_session SET confirmed_at = '2026-01-01 00:00:00'")


def _answer(page: Page) -> None:
    dialog = page.locator("#confirm-again")
    expect(dialog).to_be_visible()
    page.fill("#confirm-again-secret", ADMIN_PASSWORD)
    dialog.locator("button[type=submit]").click()


def test_the_key_of_the_backups(browser: Browser, base_url: str, e2e_data: Path) -> None:
    context = browser.new_context(base_url=base_url, viewport={"width": 320, "height": 800})
    page = context.new_page()
    login(page)
    page.goto(KEY_PAGE)
    _stale(e2e_data)
    page.locator(f"form[action='{KEY_PAGE}/start'] button").first.click()
    _answer(page)
    shown = page.locator("[data-recovery-key]")
    expect(shown).to_be_visible()
    text = shown.get_attribute("data-recovery-key") or ""
    assert page.evaluate(OVERFLOW) <= 1

    page.goto(KEY_PAGE)
    _stale(e2e_data)
    page.fill("#f-answer", text[-4:])
    page.locator(f"form[action='{KEY_PAGE}/confirm'] button").click()
    expect(page.locator("#confirm-again")).to_be_visible()
    page.locator("[data-confirm-again-cancel]").click()
    expect(page.locator("#f-answer")).to_have_value(text[-4:])
    page.locator(f"form[action='{KEY_PAGE}/confirm'] button").click()
    _answer(page)
    expect(page.locator("[data-encryption='on']")).to_be_visible()

    # Its own question first, then who is asking.
    _stale(e2e_data)
    page.locator(f"form[action='{KEY_PAGE}/off'] button").click()
    page.locator("#confirm-dialog [data-confirm-dialog-ok]").click()
    _answer(page)
    expect(page.locator("[data-encryption='off']")).to_be_visible()
    context.close()


def test_the_key_of_the_cloud_copies(browser: Browser, base_url: str, e2e_data: Path) -> None:
    context = browser.new_context(base_url=base_url, viewport={"width": 320, "height": 800})
    page = context.new_page()
    login(page)
    page.goto("/admin/cloud")
    page.locator("section[data-cloud-key] a[href='/admin/cloud/key']").click()
    assert page.evaluate(OVERFLOW) <= 1
    _stale(e2e_data)
    page.locator("form[action='/admin/cloud/key/show'] button").click()
    _answer(page)
    shown = page.locator("[data-recovery-key]")
    expect(shown).to_be_visible()
    text = shown.get_attribute("data-recovery-key") or ""
    assert page.evaluate(OVERFLOW) <= 1
    with page.expect_download() as got:
        page.locator("[data-filename]").click()
    assert got.value.suggested_filename.startswith("cloud-key-")
    assert text in Path(got.value.path()).read_text(encoding="utf-8")
    page.locator("[data-encryption-key] a.btn-primary").click()
    page.fill("#f-answer", text[-4:])
    page.locator("form[action='/admin/cloud/key/confirm'] button").click()
    expect(page.locator("[data-cloud-key='saved']")).to_be_visible()
    context.close()


def test_a_backup_and_a_list_to_take_away(page: Page, e2e_data: Path) -> None:
    login(page)
    create_athlete(page, "Вивантаження", "Олег", "1995-05-05")
    page.goto("/admin/backups")
    page.locator("[data-backup-create] button").first.click()
    for address, link in (
        ("/admin/backups", "a[href$='/download']"),
        ("/athletes", "#export-link"),
    ):
        page.goto(address)
        _stale(e2e_data)
        with page.expect_download() as got:
            page.locator(link).first.click()
            _answer(page)
        assert got.value.suggested_filename.endswith((".zip", ".csv"))


def test_the_limits_of_the_warnings(page: Page, e2e_data: Path) -> None:
    login(page)
    page.goto("/admin/personal-data")
    _stale(e2e_data)
    form = page.locator("[data-personal-settings]")
    form.locator("input[name=cards]").fill("77")
    form.locator("button[type=submit]").click()
    _answer(page)
    expect(page.locator("[data-personal-settings] input[name=cards]")).to_have_value("77")
    assert page.url.endswith("/admin/personal-data")
