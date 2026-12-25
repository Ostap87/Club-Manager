"""End-to-end smoke tests: a real server process driven by a real browser.

Run with ``pytest -m e2e tests/e2e`` (excluded from the default run). Needs a
Playwright browser: ``playwright install chromium``.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from playwright.sync_api import Page

ROOT = Path(__file__).resolve().parents[2]
ADMIN_USER = "e2e-admin"
ADMIN_PASSWORD = "E2e-Smoke-Password-2026!"
# The zone of the live server (and of its club, which chooses none), whatever the
# environment of the machine says.
SERVER_ZONE = "Europe/Kyiv"


def server_day() -> date:
    """Which day it is on the live server, for a date a test types into a page. The
    server is another process and reads the real clock: the held clock of the test
    process (``tests.conftest.club_day``, ``SCM_TEST_NOW``) does not reach it. Ask at
    the moment the date is needed, not when the file is loaded."""
    return datetime.now(ZoneInfo(SERVER_ZONE)).date()


def fits_width(page: Page, spare: int = 0) -> None:
    """The page does not scroll sideways. Compared with the width it is laid out for and
    not with ``innerWidth``: on a phone that grows together with a page that is too wide,
    so the comparison would never fail."""
    wide = page.evaluate(
        "document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert wide <= spare, f"{page.url}: {wide}px too wide"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="session")
def e2e_data(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The data directory of the live server (a test may look into its database)."""
    return tmp_path_factory.mktemp("e2e-data")


@pytest.fixture(scope="session")
def live_server(e2e_data: Path) -> Iterator[str]:
    data = e2e_data
    env = {
        **os.environ,
        "SCM_DATA_DIR": str(data),
        "SCM_SECRET_KEY": "e2e-" + "x" * 44,
        "SCM_ENV": "dev",
        "SCM_COOKIE_SECURE": "false",
        "SCM_TIMEZONE": SERVER_ZONE,
        # Tours would cover the pages the other tests click through; they are started
        # from the help button in their own test.
        "SCM_TOURS_AUTO": "false",
        # Every test signs in from a browser the server has not seen: far more new
        # browsers in a day than one account of a real club ever has.
        "SCM_NEW_DEVICES_PER_DAY": "100000",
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
        ADMIN_USER,
        "--display-name",
        "E2E Admin",
        "--club-name",
        "E2E Club",
        "--password-stdin",
        "--no-email",
        stdin=f"{ADMIN_PASSWORD}\n".encode(),
    )
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    # Links in letters (password reset) are built from this address only.
    env["SCM_PUBLIC_URL"] = url
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "uvicorn", "app.main:create_app", "--factory", "--port", str(port)],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        # A busy computer starts the program slowly; a program that fell is not waited for.
        deadline = time.monotonic() + 120
        while proc.poll() is None and time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"{url}/healthz") as r:  # noqa: S310
                    if r.status == 200:
                        break
            except OSError:
                time.sleep(0.25)
        else:
            pytest.fail(f"server did not start (exit code {proc.poll()})")
        yield url
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.fixture(scope="session")
def base_url(live_server: str) -> str:
    return live_server


def open_folds(page: Page) -> None:
    """Open every row of the settings page that opens (core/partials/_fold.html)."""
    page.evaluate("document.querySelectorAll('details.fold-item').forEach(d => { d.open = true })")
