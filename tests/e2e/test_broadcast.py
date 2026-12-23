"""The broadcasts' window in the browser: from the empty history to a sent message, on a
desktop and on a phone. The live server runs in "dev": Telegram and e-mail only log."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import server_day
from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e


def _no_sideways_scroll(page: Page) -> None:
    wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert wide <= 0, f"{page.url}: {wide}px too wide"


def _with_email(page: Page, last: str, email: str) -> None:
    today = server_day()
    create_athlete(page, last, "Тест", today.replace(year=today.year - 20, day=1).isoformat())
    athlete_id = page.url.rstrip("/").split("/")[-1].split("?")[0]
    page.goto(f"/athletes/{athlete_id}/edit")
    page.fill("[name=email]", email)
    page.locator("form button[type=submit]").last.click()
    expect(page).to_have_url(re.compile(rf"/athletes/{athlete_id}"))


def test_a_broadcast_from_the_window_to_the_history(page: Page) -> None:
    login(page)
    _with_email(page, "Розсилковий", "one@example.com")
    page.goto("/broadcasts/new")
    # Enter in the subject checks the message; it does not take a ready text.
    page.fill("#f-title", "Збори")
    page.fill("#f-text", "Вітаємо, {ім'я}!")
    page.locator("[data-pick=athletes] summary").click()
    page.get_by_label("Знайти спортсмена").fill("розсилк")
    expect(page.locator("[name=athletes]:visible")).to_have_count(1)
    page.locator("[name=athletes]:visible").check()
    # The time appears only when it is chosen.
    expect(page.locator("#f-scheduled_at")).to_be_hidden()
    page.locator("[name=when][value=later]").check()
    expect(page.locator("#f-scheduled_at")).to_be_visible()
    page.locator("[name=when][value=now]").check()
    page.locator("#f-title").press("Enter")
    expect(page).to_have_url(re.compile(r"/broadcasts/[0-9A-Z]{26}/review$"))
    expect(page.locator("[data-sample]")).to_contain_text("Вітаємо, Тест!")
    page.locator("[data-confirm-broadcast]").click()
    expect(page).to_have_url(re.compile(r"/broadcasts/[0-9A-Z]{26}$"))
    expect(page.locator("[data-recipient]")).to_have_count(1)
    page.goto("/broadcasts")
    expect(page.locator("[data-broadcast]").first).to_contain_text("Збори")


@pytest.mark.parametrize("width", [360, 390])
def test_the_pages_fit_a_phone(page: Page, width: int) -> None:
    login(page)
    page.set_viewport_size({"width": width, "height": 844})
    _with_email(page, f"Телефонний{width}", f"phone{width}@example.com")
    page.goto("/broadcasts/new")
    _no_sideways_scroll(page)
    page.fill("#f-title", "Зустріч https://meet.example.com/abc-defg-hij-klmnop-qrst-uvw-xyz")
    page.fill("#f-text", "Текст")
    page.locator("[name=segments][value=all]").check()
    page.locator("[name=when][value=later]").check()
    page.fill("#f-scheduled_at", f"{server_day() + timedelta(days=2)}T10:00")
    page.locator("[data-check]").click()
    expect(page.locator("[data-confirm-broadcast]")).to_be_visible()
    _no_sideways_scroll(page)
    page.locator("[data-confirm-broadcast]").click()
    expect(page.locator("[data-status=scheduled]")).to_be_visible()
    _no_sideways_scroll(page)
    # Cancelled before it is sent.
    page.locator("[data-cancel]").click()
    page.locator("[data-confirm-dialog-ok]").click()
    expect(page.locator("[data-status=cancelled]")).to_be_visible()
    page.goto("/broadcasts")
    _no_sideways_scroll(page)
