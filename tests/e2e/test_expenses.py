"""Expenses in a real browser: an administrator records one with a receipt, the form keeps
the file after an error, the month and the summary agree, and nothing is wider than a
phone of 360 px, in the light and in the dark theme."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.conftest import server_day
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
OVERFLOW = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
LONG = "Дужедовгаприміткабезпробілів" * 6
# Texts cut by their own box: a name must wrap, not disappear.
CUT = """() => [...document.querySelectorAll('main table td, main li span')]
  .filter((e) => e.offsetParent && getComputedStyle(e).overflowX !== 'visible'
    && e.scrollWidth > e.clientWidth + 1).map((e) => e.textContent.trim())"""


def _fill(page: Page, amount: str, category: str, note: str = "") -> None:
    page.fill("#f-spent_on", server_day().isoformat())
    page.fill("#f-amount", amount)
    page.select_option("#f-category_id", label=category)
    page.fill("#f-note", note)


def test_record_change_and_delete_an_expense(browser: Browser, base_url: str) -> None:
    page = browser.new_context(base_url=base_url, locale="uk-UA").new_page()
    login(page)
    month = server_day().isoformat()[:7]
    page.goto("/expenses")
    expect(page.locator("[data-expenses-empty] a[href='/expenses/new']")).to_be_visible()
    page.click("[data-expense-new]")

    # A refused form names the field and keeps the chosen file.
    _fill(page, "0", "Оренда", "Зал на місяць")
    page.set_input_files(
        "#f-receipt", {"name": "receipt.pdf", "mimeType": "application/pdf", "buffer": PDF}
    )
    page.click("[data-save-bar] button[type=submit]")
    expect(page.locator("#amount-error")).to_be_visible()
    expect(page.locator("input[name=receipt_held]")).to_be_checked()
    page.fill("#f-amount", "1200,50")
    page.click("[data-save-bar] button[type=submit]")
    expect(page).to_have_url(re.compile(rf"/expenses\?month={month}"))
    expect(page.locator("[data-expenses-total]")).to_have_attribute(
        "data-expenses-total", "1200.50"
    )
    link = page.locator("[data-expense] a[href*='/receipt']").first
    assert page.request.get(link.get_attribute("href") or "").body() == PDF

    # A category of the club's own, then an expense in it.
    page.goto("/expenses/categories")
    page.fill("#new-name", "Аптечка")
    page.click("[data-category-new] button[type=submit]")
    expect(page.locator("[data-category]")).to_have_count(6)
    page.goto("/expenses/new")
    _fill(page, "99.5", "Аптечка")
    page.click("[data-save-bar] button[type=submit]")
    expect(page.locator("[data-expense]")).to_have_count(2)
    expect(page.locator("[data-expenses-total]")).to_have_attribute(
        "data-expenses-total", "1300.00"
    )

    # The filters answer at once, and with them the total, the file and the months' arrows.
    page.locator("[data-filter-panel] label.pill", has_text="Аптечка").click()
    expect(page.locator("[data-expense]")).to_have_count(1)
    expect(page.locator("[data-expenses-total]")).to_have_attribute("data-expenses-total", "99.50")
    expect(page.locator("[data-expenses-csv]")).to_have_attribute(
        "href", re.compile(rf"month={month}&category=\w+")
    )
    page.locator("#expenses-month a").first.click()  # the month before
    expect(page).to_have_url(re.compile(r"/expenses\?month=[\d-]+&category=\w+"))
    expect(page.locator("[data-expenses-empty]")).to_be_visible()
    page.locator("#expenses-month a.btn-ghost").click()  # this month
    expect(page.locator("[data-expense]")).to_have_count(1)
    page.locator(".filter-chips-row [data-filter-reset]").click()
    expect(page.locator("[data-expense]")).to_have_count(2)
    expect(page).to_have_url(re.compile(rf"/expenses\?month={month}$"))

    # The summary of the month says the same sum.
    page.goto(f"/summary?month={month}")
    card = page.locator("[data-summary-expenses] [data-summary-figure=expenses]")
    expect(card).to_contain_text(re.compile(r"1\s?300"))
    expect(page.locator("[data-summary-figure=balance]")).to_contain_text("\u2212")

    # Deleted through the confirmation, the expense leaves the total.
    page.goto(f"/expenses?month={month}")
    page.locator("[data-expense]", has_text="Аптечка").locator("a[href$='/edit']").click()
    page.click("[data-expense-delete]")
    page.locator("[data-confirm-dialog-ok]").click()
    expect(page.locator("[data-expense]")).to_have_count(1)
    page.context.close()


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_pages_fit_a_phone(browser: Browser, base_url: str, scheme: str) -> None:
    context = browser.new_context(
        base_url=base_url,
        viewport={"width": 390, "height": 844},
        is_mobile=True,
        has_touch=True,
        locale="uk-UA",
        color_scheme=scheme,  # type: ignore[arg-type]
    )
    page = context.new_page()
    login(page)
    page.goto("/expenses/new")
    _fill(page, "123456789,99", "Обладнання", LONG)
    page.click("[data-save-bar] button[type=submit]")
    expect(page.locator("[data-expense]").first).to_be_visible()
    edit = page.locator("[data-expense] a[href$='/edit']").first.get_attribute("href") or ""
    month = server_day().isoformat()[:7]
    for width in (390, 360):
        page.set_viewport_size({"width": width, "height": 844})
        for path in ("/expenses", "/expenses/new", "/expenses/categories", edit):
            page.goto(path)
            assert page.evaluate(OVERFLOW) <= 0, (width, path)
            assert page.evaluate(CUT) == [], (width, path)
            table = page.locator(".table-scroll")
            if table.count():
                assert table.first.evaluate("e => e.scrollWidth - e.clientWidth") <= 0, width
        page.goto(f"/summary?month={month}")
        assert page.evaluate(OVERFLOW) <= 0, (width, "summary")
    context.close()
