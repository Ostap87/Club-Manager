"""The public form «Записатися на пробне» in a real browser: the administrator switches
the link on, a visitor who is not signed in sends the form, and the administrator sees
the request on ``/trials``.

The live server of ``tests/e2e/conftest.py`` runs the installed modules only, and core
does not mount ``core.public_router`` yet, so this file starts a server of its own with
``app_with_public_routes`` (the module added to ``SCM_MODULES``, its public routes
mounted): the two changes core is asked for, and nothing else."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from fastapi import FastAPI
from playwright.sync_api import Browser, expect

from tests.e2e.conftest import ADMIN_PASSWORD, ADMIN_USER, ROOT, SERVER_ZONE, _free_port, server_day

pytestmark = pytest.mark.e2e

TRIALS = "app.modules.trials"


def app_with_public_routes() -> FastAPI:
    """The application factory of this file's server."""
    from app.core.modules.registry import registry
    from app.main import create_app
    from app.modules.trials.public_router import PUBLIC_ROUTER_EXTENSION_POINT

    app = create_app()
    if "/api/v1/trials/public/{token}" not in app.openapi()["paths"]:
        for _module, router in registry.extensions(PUBLIC_ROUTER_EXTENSION_POINT):
            app.include_router(router)
        app.openapi_schema = None
    return app


@pytest.fixture(scope="module")
def trials_server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    from app.core.config import DEFAULT_MODULES

    modules = DEFAULT_MODULES if TRIALS in DEFAULT_MODULES else [*DEFAULT_MODULES, TRIALS]
    data: Path = tmp_path_factory.mktemp("e2e-trials")
    env = {
        **os.environ,
        "SCM_DATA_DIR": str(data),
        "SCM_SECRET_KEY": "e2e-trials-" + "x" * 40,
        "SCM_ENV": "dev",
        "SCM_COOKIE_SECURE": "false",
        "SCM_TIMEZONE": SERVER_ZONE,
        "SCM_TOURS_AUTO": "false",
        "SCM_MODULES": ",".join(modules),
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
    env["SCM_PUBLIC_URL"] = url
    proc = subprocess.Popen(  # noqa: S603
        [
            sys.executable,
            "-m",
            "uvicorn",
            "tests.e2e.test_trials:app_with_public_routes",
            "--factory",
            "--port",
            str(port),
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(480):  # a busy computer starts it slowly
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


def test_a_visitor_sends_the_form_and_the_administrator_sees_the_trial(
    browser: Browser, trials_server: str
) -> None:
    admin = browser.new_context(base_url=trials_server)
    visitor = browser.new_context(base_url=trials_server)
    try:
        page = admin.new_page()
        page.goto("/login")
        page.fill("#f-username", ADMIN_USER)
        page.fill("#f-password", ADMIN_PASSWORD)
        page.click("button[type=submit]")
        page.wait_for_load_state("networkidle")

        page.goto("/trials/links")
        page.locator("[data-trial-link-on]").first.click()
        url = page.locator("[data-trial-link-url]").first.inner_text()
        assert "/trial/" in url

        form = visitor.new_page()
        form.goto(url)
        expect(form.locator("[data-trial-public-form]")).to_be_visible()
        expect(form.locator("nav")).to_have_count(0)
        born = date(server_day().year - 12, 4, 20).isoformat()
        form.fill("#f-first_name", "Остап")
        form.fill("#f-last_name", "Пробненко")
        form.fill("#f-birth_date", born)
        form.fill("#f-phone", "+380501234598")
        form.fill("#f-comment", "Хочу спробувати")
        form.check("#f-consent")
        form.locator("[data-trial-public-send]").click()
        # A minor: the parent's contact is required.
        expect(form.locator("[data-error-summary]")).to_be_visible()
        form.fill("#f-parent_name", "Олена Пробненко")
        form.fill("#f-parent_phone", "+380671234598")
        form.check("#f-consent")
        form.locator("[data-trial-public-send]").click()
        expect(form.locator("[data-trial-public-done]")).to_be_visible()

        page.goto("/trials")
        row = page.locator("[data-trial-row]", has_text="Пробненко")
        expect(row).to_have_count(1)
        expect(row).to_have_attribute("data-trial-status", "requested")
        expect(row.locator("[data-trial-newcomer]")).to_be_visible()
        expect(page.locator('[data-stat="requests"]')).to_have_text("1")
        row.locator("select[name=status]").select_option("scheduled")
        row.locator("[data-trial-quick] button[type=submit]").click()
        expect(page.locator('[data-trial-row][data-trial-status="scheduled"]')).to_have_count(1)
    finally:
        visitor.close()
        admin.close()
