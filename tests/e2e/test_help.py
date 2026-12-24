"""The user manual through the browser: from a page to its chapter, the search, the page
for printing."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

LOADED = "(img) => img.complete && img.naturalWidth > 0"


def test_from_a_page_to_its_chapter_and_around(page: Page, base_url: str) -> None:
    login(page)

    # The "?" of a page knows the chapter that explains it.
    page.goto("/athletes")
    page.locator("[data-topbar-row] [data-help-open]:visible").click()
    page.locator("#help-dialog [data-manual-here]").click()
    expect(page).to_have_url(f"{base_url}/help/athletes")
    article = page.locator("[data-manual-article]")
    expect(article.locator("h1")).to_have_text("Спортсмени")
    # Written as Markdown, shown as a page: steps are a numbered list, names are bold.
    expect(article.locator(".manual ol > li").first).to_be_visible()
    assert "**" not in article.inner_text()
    # The pictures are there (made by scripts/manual_shots.py).
    picture = article.locator(".manual figure img").first
    picture.scroll_into_view_if_needed()
    expect(picture).to_be_visible()
    assert picture.evaluate(f"(img) => img.decode().then(() => ({LOADED})(img))")
    # "Open this page" goes back to the page the chapter is about.
    expect(article.locator("[data-manual-open]")).to_have_attribute("href", "/athletes")

    # The contents, and the search by a word of the text.
    page.locator("nav.breadcrumb a").click()
    expect(page).to_have_url(f"{base_url}/help")
    expect(page.locator("[data-manual-chapter]").first).to_be_visible()
    page.fill("main input[name=q]", "резервні коди")
    page.keyboard.press("Enter")
    expect(page).to_have_url(re.compile(r"/help\?q="))
    expect(page.locator("[data-manual-hits] a[href='/help/sign-in-protection']")).to_be_visible()

    # Everything on one page for paper: every chapter of the contents, once.
    page.goto("/help")
    listed = page.locator("[data-manual-chapter]").count()
    assert listed >= 40
    page.goto("/help/print")
    expect(page.locator("article.manual-chapter")).to_have_count(listed)
    expect(page.locator("[data-manual-book] nav a")).to_have_count(listed)
    assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 1
