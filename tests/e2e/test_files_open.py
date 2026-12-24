"""A tap on a scan saves the whole file under a readable name and leaves no empty page, on a
phone and on a computer; a cut file is refused in words."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from playwright.sync_api import Browser, expect

from tests.e2e.conftest import server_day
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\n" + b"0 " * 20_000 + b"\ntrailer<<>>\n%%EOF\n"


@pytest.mark.parametrize("phone", [True, False])
def test_a_receipt_is_saved_whole_and_the_page_stays(
    browser: Browser, base_url: str, phone: bool
) -> None:
    size = {"width": 360, "height": 740} if phone else {"width": 1280, "height": 900}
    context = browser.new_context(
        base_url=base_url, locale="uk-UA", viewport=size, is_mobile=phone, has_touch=phone
    )
    try:
        page = context.new_page()
        login(page)
        day = server_day()
        page.goto("/expenses/new")
        page.fill("#f-spent_on", day.isoformat())
        page.fill("#f-amount", "77")
        page.select_option("#f-category_id", label="Оренда")
        name = "Дуже довга назва чека за оренду залу (копія).pdf"
        cut = {"name": name, "mimeType": "application/pdf", "buffer": PDF[:9000]}
        page.set_input_files("#f-receipt", cut)
        page.click("[data-save-bar] button[type=submit]")
        expect(page.locator("main")).to_contain_text("Файл пошкоджено")
        page.set_input_files("#f-receipt", {**cut, "buffer": PDF})
        page.click("[data-save-bar] button[type=submit]")
        expect(page).to_have_url(re.compile(r"/expenses\?month="))

        link = page.locator("[data-expense] a[href*='/receipt']").locator("visible=true").first
        address = page.url
        with page.expect_download() as waiting:
            link.click()
        saved = waiting.value
        assert saved.suggested_filename == f"Чек {day:%d.%m.%Y}.pdf"
        assert Path(saved.path()).read_bytes() == PDF
        assert page.url == address
        # No tab is left behind that shows nothing.
        assert [p.url for p in context.pages if p.url in ("", "about:blank")] == []
        # The other tests of this server start with no expenses.
        spent = (link.get_attribute("href") or "").split("/")[2]
        token = page.request.get("/api/v1/auth/me").json()["csrf_token"]
        r = page.request.delete(f"/api/v1/expenses/{spent}", headers={"X-CSRF-Token": token})
        assert r.status == 204, r.text()
    finally:
        context.close()
