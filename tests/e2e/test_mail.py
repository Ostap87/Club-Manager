"""Mail in a real browser, against the in-memory demo server (SCM_MAIL_FAKE_SERVER):
connect a mailbox, open a message (sandboxed frame), reply, find the reply in "Sent".

The test starts its own server process: the shared e2e server runs without the fake
mail server, and a real mailbox is never contacted."""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.e2e

ROOT = Path(__file__).resolve().parents[2]
USER = "mail-admin"
PASSWORD = "Lystok-Kavun-Sosna-731!"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="module")
def mail_server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    data = tmp_path_factory.mktemp("e2e-mail")
    env = {
        **os.environ,
        "SCM_DATA_DIR": str(data),
        "SCM_SECRET_KEY": "e2e-mail-" + "y" * 44,
        "SCM_ENV": "dev",
        "SCM_COOKIE_SECURE": "false",
        "SCM_TOURS_AUTO": "false",  # a tour would cover the page the test clicks on
        "SCM_MAIL_FAKE_SERVER": "true",
        "PYTHONIOENCODING": "utf-8",
    }

    def cli(*args: str, stdin: bytes | None = None) -> None:
        subprocess.run(  # noqa: S603
            [sys.executable, "-m", "app.cli", *args],
            cwd=ROOT,
            env=env,
            input=stdin,
            check=True,
            capture_output=True,
        )

    cli("db", "upgrade")
    cli(
        "create-admin",
        "--username",
        USER,
        "--display-name",
        "Mail Admin",
        "--club-name",
        "Mail Club",
        "--password-stdin",
        "--no-email",
        stdin=f"{PASSWORD}\n".encode(),
    )
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "uvicorn", "app.main:create_app", "--factory", "--port", str(port)],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(120):
            try:
                with urllib.request.urlopen(f"{url}/healthz") as r:  # noqa: S310
                    if r.status == 200:
                        break
            except OSError:
                time.sleep(0.25)
        else:
            pytest.fail("server did not start")
        yield url
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def _wait_for(page: Page, selector: str, text: str, timeout: float = 20) -> None:
    """Reload until the background worker has brought the message in."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if page.locator(selector, has_text=text).count():
            return
        time.sleep(0.5)
        page.reload()
    raise AssertionError(f"{text!r} did not appear")


def test_connect_read_reply_and_see_it_in_sent(page: Page, mail_server: str) -> None:
    base = mail_server
    page.goto(f"{base}/login")
    page.fill("#f-username", USER)
    page.fill("#f-password", PASSWORD)
    page.click("button[type=submit]")
    expect(page).not_to_have_url(re.compile(r"/login"))

    page.goto(f"{base}/mail")
    expect(page.locator("[data-mail-empty]")).to_be_visible()
    page.goto(f"{base}/mail/mailboxes/new")
    expect(page.locator("input[name=append_sent]")).not_to_be_checked()  # Gmail saves itself
    page.check("input[name=provider][value=other]")
    expect(page.locator("input[name=append_sent]")).to_be_checked()
    page.fill("#f-display_name", "Клуб")
    page.fill("#f-address", "club@example.org")
    page.fill("#f-password", "any-password")
    page.fill("#f-imap_host", "imap.example.org")
    page.fill("#f-smtp_host", "smtp.example.org")
    page.locator("[data-mailbox-form] button[type=submit]").click()
    # One status after the save: "saved, checking", then "saved, the connection works".
    expect(page).to_have_url(re.compile(r"/mail/mailboxes/[0-9A-Z]{26}\?saved=1$"))
    expect(page.locator("[data-test-status=ok]")).to_be_visible(timeout=15_000)
    expect(page.locator("#mail-test")).to_contain_text("Збережено. З'єднання працює")

    page.goto(f"{base}/mail")
    _wait_for(page, "[data-message]", "Питання щодо тренування")
    page.locator("[data-message]", has_text="Розклад зборів").click()
    expect(page.locator("[data-subject]")).to_have_text("Розклад зборів")
    frame = page.frame_locator("[data-body-frame]")
    expect(frame.locator("body")).to_contain_text("Розклад зборів", timeout=15_000)
    expect(page.locator("[data-images-blocked]")).to_be_visible()
    expect(frame.locator("img[data-blocked]")).to_have_count(1)
    expect(page.locator("[data-attachment]")).to_contain_text("rozklad.txt")

    page.locator("[data-reply]").click()
    expect(page.locator("#f-subject")).to_have_value("Re: Розклад зборів")
    expect(page.locator("#f-to")).to_have_value("info@federation.example.org")
    page.fill("#f-body", "Дякуємо, отримали.")
    page.locator("[data-send]").click()
    expect(page).to_have_url(re.compile(r"/mail\?mb="))

    page.locator("[data-folder=sent]").click()
    _wait_for(page, "[data-message]", "Re: Розклад зборів")


def test_the_mailbox_form_links_its_errors_to_the_fields(page: Page, mail_server: str) -> None:
    """A form submitted with errors shows the error summary; its link focuses the field."""
    base = mail_server
    page.goto(f"{base}/login")
    page.fill("#f-username", USER)
    page.fill("#f-password", PASSWORD)
    page.click("button[type=submit]")
    expect(page).not_to_have_url(re.compile(r"/login"))
    page.goto(f"{base}/mail/mailboxes/new")
    page.check("input[name=provider][value=other]")
    page.fill("#f-address", "not-an-address")
    page.fill("#f-imap_host", "imap.example.org")
    page.fill("#f-smtp_host", "smtp.example.org")
    page.locator("[data-mailbox-form] [data-save-bar] button[type=submit]").click()
    summary = page.locator("[data-error-summary]")
    expect(summary).to_be_focused()
    link = summary.locator('a[href="#f-address"]')
    expect(link).to_have_count(1)
    expect(page.locator("#f-address")).to_have_attribute("aria-invalid", "true")
    link.click()
    expect(page.locator("#f-address")).to_be_focused()
    expect(page.locator("label[for=f-password] [data-required-mark]")).to_have_count(1)
