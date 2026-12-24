"""2FA in a real browser: enable with the authenticator code, sign in with a second step,
then the command on the computer resets it (other e2e tests share this admin)."""

from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pyotp
import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import ADMIN_PASSWORD, ADMIN_USER, ROOT

pytestmark = pytest.mark.e2e


def _password_step(page: Page) -> None:
    page.goto("/login")
    page.fill("#f-username", ADMIN_USER)
    page.fill("#f-password", ADMIN_PASSWORD)
    page.click("button[type=submit]")


def test_enable_login_with_code_and_reset_by_the_command(page: Page, e2e_data: Path) -> None:
    _password_step(page)
    expect(page).not_to_have_url(re.compile(r"/login"))

    page.goto("/account/2fa")
    page.locator("form[action='/account/2fa/setup'] button[type=submit]").click()
    expect(page.locator("[data-qr] svg")).to_be_visible()
    secret = page.locator("[data-manual-key]").inner_text().replace(" ", "")
    totp = pyotp.TOTP(secret)
    page.fill("#f-code", totp.now())
    page.locator("form[action='/account/2fa/confirm'] button[type=submit]").click()
    # The form first asks whether the session is confirmed, then goes; ten codes are
    # hashed on the way, which takes long on a busy machine.
    expect(page.locator("[data-recovery-codes] li")).to_have_count(10, timeout=20_000)
    codes = page.locator("[data-recovery-codes] li").all_inner_texts()
    assert len(codes) == 10

    try:
        page.context.clear_cookies()
        _password_step(page)
        expect(page).to_have_url(re.compile(r"/login/2fa"))
        page.goto("/athletes")  # the half-signed-in session reaches nothing
        expect(page).to_have_url(re.compile(r"/login"))
        page.goto("/login/2fa")
        page.fill("#f-code", "000000")
        page.click("form[action='/login/2fa'] button[type=submit]")
        expect(page.locator(".alert-error")).to_be_visible()
        # The code of the next period: the current one was spent on the setup.
        page.fill("#f-code", totp.at(time.time() + 30))
        page.click("form[action='/login/2fa'] button[type=submit]")
        expect(page).not_to_have_url(re.compile(r"/login"))
        expect(page.locator("nav details[data-nav-group=athletes]")).to_be_visible()
        page.goto("/account/2fa")
        expect(page.locator("[data-2fa-replace]")).to_be_visible()
        # Obligatory for an administrator: another phone, but no switching off.
        expect(page.locator("#f-dis-pw")).to_have_count(0)
    finally:
        # The account is shared with the other tests: the command on the computer.
        env = {
            **os.environ,
            "SCM_DATA_DIR": str(e2e_data),
            "SCM_SECRET_KEY": "e2e-" + "x" * 44,
            "SCM_ENV": "dev",
        }
        cli = [sys.executable, "-m", "app.cli", "reset-2fa", "--username", ADMIN_USER]
        subprocess.run(cli, cwd=ROOT, env=env, check=True, capture_output=True)  # noqa: S603
    page.context.clear_cookies()
    _password_step(page)
    expect(page).not_to_have_url(re.compile(r"/login"))


def test_a_session_open_for_long_is_asked_before_the_form_goes(page: Page, e2e_data: Path) -> None:
    _password_step(page)
    expect(page).not_to_have_url(re.compile(r"/login"))
    with sqlite3.connect(e2e_data / "scm.db") as c:
        c.execute("UPDATE user_session SET confirmed_at = '2026-01-01 00:00:00'")
    page.goto("/account/2fa")
    page.locator("form[action='/account/2fa/setup'] button[type=submit]").click()
    dialog = page.locator("#confirm-again")
    expect(dialog).to_be_visible()
    expect(dialog.locator("[data-pw-reveal]")).to_have_count(1)
    page.fill("#confirm-again-secret", "Wrong-Horse-77")
    dialog.locator("button[type=submit]").click()
    expect(dialog.locator("[data-confirm-again-error]")).to_be_visible()
    page.fill("#confirm-again-secret", ADMIN_PASSWORD)
    dialog.locator("button[type=submit]").click()
    expect(page.locator("[data-qr] svg")).to_be_visible()
