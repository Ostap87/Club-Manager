"""Telegram through the browser (dry run: the dev server never calls Telegram): the
admin adds a demo channel, composes a post from a template, and sees it sent."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e


def test_compose_post_to_demo_channel(page: Page) -> None:
    login(page)
    page.goto("/")
    page.locator("aside.sidebar nav a", has_text="Зв'язок").click()
    page.locator("[data-section-tab='/telegram']").click()
    expect(page).to_have_url(re.compile(r"/telegram$"))
    expect(page.locator("[data-tg-tabs]")).to_be_visible()

    page.locator("[data-tg-tabs] a", has_text="Канали та групи").click()
    page.fill("#f-chat", "-1009000000001")
    page.fill("#f-title", "Демо-канал")
    page.locator("button[type=submit]", has_text="Додати й перевірити").click()
    expect(page).to_have_url(re.compile(r"/telegram/chats/[0-9A-Z]{26}$"))

    # The background check marks the channel as postable (dry run): reload until then.
    compose = page.locator("[data-compose]")
    for _ in range(20):
        if compose.count():
            break
        page.wait_for_timeout(500)
        page.reload()
    compose.click()

    page.locator("summary", has_text="Тренування скасовано").click()
    form = page.locator('form[data-template="training_cancelled"]')
    form.locator("input[name=date]").fill("15.01")
    form.locator("input[name=time]").fill("18:00")
    form.locator("button[type=submit]").click()
    expect(page.locator("#f-text")).to_have_value(
        re.compile(r"<b>Тренування скасовано</b>\n15\.01 18:00")
    )
    page.check("input[name=silent]")
    page.locator("[data-send-post]").click()
    expect(page).to_have_url(re.compile(r"/telegram/posts/[0-9A-Z]{26}$"))

    status = page.locator("[data-post-status]")
    for _ in range(20):
        if status.get_attribute("data-post-status") == "sent":
            break
        page.wait_for_timeout(500)
        page.reload()
    expect(status).to_have_text("Надіслано")
    page.goto("/telegram/posts")
    expect(page.locator("[data-post]").first).to_contain_text("Тренування скасовано")
