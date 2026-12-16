"""Storage and cloud tabs through the browser: the admin sees disk numbers on
"Місце на диску" and the "not connected" state on "Копії в хмарі" (light and dark)."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e


def test_storage_and_cloud_tabs(page: Page) -> None:
    login(page)
    page.goto("/admin/storage")
    expect(page.locator("[data-storage-disk]")).to_be_visible()
    expect(page.locator("[data-free]")).to_contain_text("Б")
    expect(page.locator("[data-part='database']")).to_be_visible()
    expect(page.locator("[data-storage-cloud]")).to_contain_text("Хмару не підключено")

    expect(page.locator("a[href='/admin/cloud']").first).to_be_attached()  # the tab exists
    page.goto("/admin/cloud")
    expect(page).to_have_url(re.compile(r"/admin/cloud$"))
    expect(page.locator("[data-cloud-account='not_connected']")).to_be_visible()
    expect(page.locator("[data-cloud-account]")).to_contain_text("Google Диск")

    # dark theme: the same page renders with the dark class
    dark = page.evaluate("document.documentElement.classList.contains('dark')")
    page.evaluate("document.querySelector('[data-theme-toggle]').click()")
    expect(page.locator("html")).to_have_class(
        re.compile(r"\bdark\b") if not dark else re.compile(r"^(?!.*\bdark\b)")
    )
    expect(page.locator("[data-cloud-account='not_connected']")).to_be_visible()
