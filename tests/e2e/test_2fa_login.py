"""2FA in a real browser: enable with the authenticator code, sign in with a second step,
then switch it off again with a recovery code (other e2e tests share this admin)."""

from __future__ import annotations

import re
import time

import pyotp
import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import ADMIN_PASSWORD, ADMIN_USER

pytestmark = pytest.mark.e2e


def _password_step(page: Page) -> None:
    page.goto("/login")
    page.fill("#f-username", ADMIN_USER)
    page.fill("#f-password", ADMIN_PASSWORD)
    page.click("button[type=submit]")


def test_enable_login_with_code_and_disable(page: Page) -> None:
    _password_step(page)
    expect(page).not_to_have_url(re.compile(r"/login"))

    page.goto("/account/2fa")
    page.locator("form[action='/account/2fa/setup'] button[type=submit]").click()
    expect(page.locator("[data-qr] svg")).to_be_visible()
    secret = page.locator("[data-manual-key]").inner_text().replace(" ", "")
    totp = pyotp.TOTP(secret)
    page.fill("#f-code", totp.now())
    page.locator("form[action='/account/2fa/confirm'] button[type=submit]").click()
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
    finally:
        page.goto("/account/2fa")
        if page.locator("#f-dis-pw").count():
            page.fill("#f-dis-pw", ADMIN_PASSWORD)
            page.fill("#f-dis-code", codes[0])
            page.locator("form[action='/account/2fa/disable'] button[type=submit]").click()
            page.locator("dialog button[value=ok]").click()
            expect(page.locator("form[action='/account/2fa/setup']")).to_be_visible()
