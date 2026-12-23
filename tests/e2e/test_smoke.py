"""Smoke tests through the browser: login, add an athlete, add a result, import CSV."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import ADMIN_PASSWORD, ADMIN_USER, server_day

pytestmark = pytest.mark.e2e


def login(page: Page, password: str = ADMIN_PASSWORD) -> None:
    page.goto("/login")
    page.fill("#f-username", ADMIN_USER)
    page.fill("#f-password", password)
    page.click("button[type=submit]")


def create_athlete(page: Page, last: str, first: str, birth: str) -> str:
    page.goto("/athletes/new")
    page.fill("#f-last_name", last)
    page.fill("#f-first_name", first)
    page.fill("#f-birth_date", birth)
    page.locator("form button[type=submit]").last.click()
    page.wait_for_load_state("networkidle")
    page.goto(f"/athletes?q={last}")
    page.locator(f"a[href^='/athletes/']:has-text('{last}')").first.click()
    expect(page).to_have_url(re.compile(r"/athletes/[0-9A-Z]{26}$"))
    return page.url


def test_login(page: Page) -> None:
    login(page, "wrong-password-123")
    expect(page).to_have_url(re.compile(r"/login"))
    login(page)
    expect(page).not_to_have_url(re.compile(r"/login"))
    # The menu is grouped; a group opens on click and stays open on the next page.
    athletes = page.locator("nav a[href='/athletes']").first
    expect(athletes).to_be_hidden()
    page.click("nav details[data-nav-group=athletes] > summary")
    expect(athletes).to_be_visible()
    page.wait_for_function("document.cookie.includes('scm_nav_open=athletes')")
    page.goto("/account/password")
    expect(page.locator("nav a[href='/athletes']").first).to_be_visible()
    # Pin an entry: it appears at the top of the menu, outside its group.
    page.click("nav [data-nav-pin='/athletes']")
    expect(page.locator("nav > .nav-row a[href='/athletes']")).to_be_visible()
    page.locator("nav > .nav-row [data-nav-pin='/athletes']").click()
    expect(page.locator("nav > .nav-row a[href='/athletes']")).to_have_count(0)


def test_possible_duplicate_is_shown_and_confirmed(page: Page) -> None:
    """The warning keeps what was typed; Enter asks again, the second button saves."""
    login(page)

    def fill(first: str, phone: str) -> None:
        page.goto("/athletes/new")
        page.fill("#f-last_name", "Подвійний")
        page.fill("#f-first_name", first)
        page.fill("#f-birth_date", "1991-02-03")
        page.locator("#f-phone").evaluate(
            "e => e.closest('details') && (e.closest('details').open = true)"
        )
        page.fill("#f-phone", phone)
        page.locator("form button[type=submit]").last.click()
        page.wait_for_load_state("networkidle")

    fill("Перший", "+380661234509")
    first_url = page.url
    fill("Другий", "066 123 45 09")
    warning = page.locator("[data-duplicate-warning]")
    expect(warning).to_be_visible()
    expect(warning.locator("[data-duplicate] a")).to_have_text("Подвійний Перший")
    expect(page.locator("#f-first_name")).to_have_value("Другий")
    page.locator("#f-first_name").press("Enter")  # not a confirmation
    page.wait_for_load_state("networkidle")
    expect(warning).to_be_visible()
    page.set_viewport_size({"width": 360, "height": 740})
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.locator("button[name=confirm_duplicate]").click()
    page.wait_for_load_state("networkidle")
    expect(warning).to_have_count(0)
    assert re.search(r"/athletes/[0-9A-Z]{26}", page.url) and page.url != first_url


def test_password_rules_checklist(page: Page) -> None:
    login(page)
    page.goto("/account/password")
    rules = page.locator("#f-new-rules")
    assert rules.locator(".pw-rule-ok").count() == 0
    page.fill("#f-new", "пароль")  # lower-case Cyrillic only
    expect(rules.locator("[data-rule=lower]")).to_have_class(re.compile("pw-rule-ok"))
    expect(rules.locator("[data-rule=upper]")).not_to_have_class(re.compile("pw-rule-ok"))
    page.fill("#f-new", "Мій-пароль-2026")
    expect(rules.locator(".pw-rule-ok")).to_have_count(4)
    # Every password field has its own eye button.
    eye = page.locator("[data-pw-reveal][aria-controls=f-new]")
    expect(eye).to_have_attribute("aria-label", "Показати пароль")
    eye.click()
    expect(page.locator("#f-new")).to_have_attribute("type", "text")
    expect(page.locator("#f-confirm")).to_have_attribute("type", "password")
    expect(eye).to_have_attribute("aria-label", "Сховати пароль")
    eye.click()
    expect(page.locator("#f-new")).to_have_attribute("type", "password")
    # current, new, repeat, and the password that confirms a new e-mail address
    expect(page.locator("[data-pw-reveal]")).to_have_count(4)


def test_password_eye_on_login(page: Page) -> None:
    page.goto("/login")
    eye = page.locator("[data-pw-reveal][aria-controls=f-password]")
    page.fill("#f-password", "typo-check")
    eye.click()
    expect(page.locator("#f-password")).to_have_attribute("type", "text")
    expect(page.locator("#f-password")).to_have_value("typo-check")


def test_add_athlete(page: Page) -> None:
    login(page)
    page.goto("/athletes/new")
    # A minor without an emergency contact is rejected and the form says why.
    page.fill("#f-last_name", "Неповнолітній")
    page.fill("#f-first_name", "Тест")
    page.fill("#f-birth_date", date(server_day().year - 10, 1, 1).isoformat())
    page.locator("form button[type=submit]").last.click()
    expect(page.locator(".field-error").first).to_be_visible()

    create_athlete(page, "Тестенко", "Остап", "1995-05-05")
    expect(page.locator("h1, h2").filter(has_text="Тестенко").first).to_be_visible()

    # Search from another page: Ctrl+K, type, Enter opens the profile (athletes are the
    # entity searched by default).
    page.goto("/account/password")
    page.keyboard.press("Control+k")
    expect(page.locator("#quick-search")).to_be_visible()
    expect(page.locator("[data-search-scope=athletes]")).to_be_checked()
    # Enter right after typing waits for the answer instead of doing nothing.
    page.fill("#quick-search-input", "тестен")
    page.keyboard.press("Enter")
    expect(page).to_have_url(re.compile(r"/athletes/[0-9A-Z]{26}$"))
    # The box in the top bar opens the same dialog; Esc closes it.
    page.click("[data-topbar-row] [data-quick-search-open]")
    expect(page.locator("#quick-search")).to_be_visible()
    # Another entity: its pill changes the placeholder and is remembered on the device.
    page.click("label:has([data-search-scope=clubs])")
    expect(page.locator("#quick-search-input")).to_have_attribute(
        "placeholder", re.compile("клубу")
    )
    page.keyboard.press("Escape")
    expect(page.locator("#quick-search")).to_be_hidden()
    page.reload()
    page.keyboard.press("Control+k")
    expect(page.locator("[data-search-scope=clubs]")).to_be_checked()
    page.click("label:has([data-search-scope=athletes])")
    page.keyboard.press("Escape")
    expect(page.locator("#quick-search")).to_be_hidden()


def test_add_result(page: Page) -> None:
    login(page)
    create_athlete(page, "Результатенко", "Марко", "1998-08-08")
    # The profile has tabs: results live in a block under "competitions",
    # hidden until the tab is opened.
    block = page.locator("details[data-block=results]")
    summary = block.locator("details:has(form[action$='/results']) > summary")
    expect(summary).to_be_hidden()
    page.click("[data-tabs] [data-tab=competitions]")
    if block.get_attribute("open") is None:
        block.locator("> summary").click()
    summary.click()
    page.fill("#rs-new-name", "Кубок E2E")
    page.fill("#rs-new-date", server_day().isoformat())
    page.select_option("#rs-new-place", "1")
    page.locator("form[action$='/results'] button[type=submit]").click()
    page.wait_for_load_state("networkidle")
    # Back on the profile the same tab is open again.
    expect(page.locator("[data-tabs] [data-tab=competitions]")).to_have_attribute(
        "aria-selected", "true"
    )
    expect(page.get_by_text("Кубок E2E").first).to_be_visible()
    # Progress is the first block of the "history" tab (no header button any more).
    page.click("[data-tabs] [data-tab=history]")
    expect(page.locator("section#progress")).to_be_visible()
    page.goto("/results")
    expect(page.get_by_text("Результатенко").first).to_be_visible()


def test_import_csv(page: Page, tmp_path: Path) -> None:
    login(page)
    csv = tmp_path / "athletes.csv"
    csv.write_text(
        "Прізвище;Ім'я;Дата народження\nІмпортенко;Ліна;03.03.2001\n", encoding="utf-8-sig"
    )
    page.goto("/athletes/import")
    page.set_input_files("#import-file", str(csv))
    page.click("#import-preview")
    expect(page.locator("tr[data-outcome='create']")).to_have_count(1)
    page.click("#import-commit")
    expect(page.locator("#import-done")).to_be_visible()
    page.goto("/athletes?q=Імпортенко")
    expect(page.locator("#results [data-athlete-card]", has_text="Імпортенко")).to_be_visible()


def test_import_csv_sends_every_ticked_row(page: Page, tmp_path: Path) -> None:
    login(page)
    csv = tmp_path / "relatives.csv"
    rows = "".join(
        f"Родиненко;{first};0{day}.03.2001;0671119988\n"
        for day, first in enumerate(("Ліна", "Ніна", "Інна"), start=1)
    )
    csv.write_text("Прізвище;Ім'я;Дата народження;Телефон\n" + rows, encoding="utf-8-sig")
    page.goto("/athletes/import")
    page.set_input_files("#import-file", str(csv))
    page.click("#import-preview")
    ticks = page.locator("input[name=confirm_line]")
    expect(ticks).to_have_count(2)
    ticks.nth(0).check()
    ticks.nth(1).check()
    with page.expect_request(lambda r: r.method == "POST") as sent:
        page.click("#import-commit")
    assert (sent.value.post_data or "").count("confirm_line=") == 1
    expect(page.locator("#import-done")).to_be_visible()
    page.goto("/athletes?q=Родиненко")
    expect(page.locator("#results [data-athlete-card]")).to_have_count(3)


def test_users_fit_a_phone_screen(page: Page) -> None:
    login(page)
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto("/admin/users")
    card = page.locator(f"[data-user-card={ADMIN_USER}]")
    expect(card.locator("[data-user-position]")).to_have_count(0)
    card.locator("summary").click()
    expect(card.get_by_role("link", name="Відкрити й змінити")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
