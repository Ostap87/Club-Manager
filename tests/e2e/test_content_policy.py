"""No page needs more than the Content-Security-Policy allows: the browser itself reports
what it refused, on every page of the menu, the settings and the sheets for printing."""

from __future__ import annotations

import io

import pytest
from PIL import Image
from playwright.sync_api import Page

from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e

LISTEN = """document.addEventListener("securitypolicyviolation", (e) => {
  const seen = JSON.parse(sessionStorage.getItem("csp") || "[]");
  seen.push(`${location.pathname}: ${e.violatedDirective} ${e.blockedURI} ${e.sample}`);
  sessionStorage.setItem("csp", JSON.stringify(seen));
})"""
LINKS = """() => [...document.querySelectorAll("a[href^='/']")]
  .map((a) => a.getAttribute("href").split("#")[0])
  .filter((h) => h && !/export|csv|download|logout|\\.\\w+$|\\/file/.test(h))"""


def test_no_page_is_refused_anything(page: Page) -> None:
    page.add_init_script(LISTEN)
    login(page)
    profile = create_athlete(page, "Політика", "Олег", "1995-05-05")
    addresses = [profile, f"{profile}/sheet", f"{profile}/consent-form", "/offline"]
    for start in ("/", "/admin/storage"):
        page.goto(start)
        addresses += page.evaluate(LINKS)
    for address in dict.fromkeys(addresses):
        page.goto(address)
    assert len(set(addresses)) > 25  # the menu was read
    assert page.evaluate("JSON.parse(sessionStorage.getItem('csp') || '[]')") == []


def test_the_styles_that_left_the_pages_still_work(page: Page) -> None:
    login(page)
    profile = create_athlete(page, "Друк", "Ірина", "1995-05-05")
    page.goto(f"{profile}/sheet")
    shown = "(s) => getComputedStyle(document.querySelector(s)).%s"
    assert page.evaluate(shown % "backgroundColor", ".sheet-page") == "rgb(255, 255, 255)"
    page.goto("/offline")
    assert page.evaluate(shown % "display", "body") == "grid"
    # A bar has the width of its share.
    page.goto("/admin/storage")
    bar = page.locator("main .h-full[class*='%]']").first
    share = bar.evaluate(
        "(e) => [Number(/(?:^| )w-\\[(\\d+)%\\]/.exec(e.className)[1]),"
        " 100 * e.getBoundingClientRect().width / e.parentElement.getBoundingClientRect().width]"
    )
    assert share[0] > 0 and abs(share[0] - share[1]) < 1


def test_a_picture_opened_by_itself_is_in_the_middle(page: Page) -> None:
    login(page)
    profile = create_athlete(page, "Світлина", "Ніна", "1995-05-05")
    picture = io.BytesIO()
    Image.new("RGB", (300, 200), "red").save(picture, "PNG")
    page.goto(f"{profile}/edit")
    page.set_input_files(
        "input[type=file][name=photo]",
        {"name": "a.png", "mimeType": "image/png", "buffer": picture.getvalue()},
    )
    page.locator("form button[type=submit]").last.click()
    page.wait_for_load_state("networkidle")
    answer = page.goto(f"{profile}/photo")
    assert answer is not None and answer.headers["content-type"].startswith("image/")
    box = page.locator("img").bounding_box()
    size = page.viewport_size
    assert box is not None and size is not None
    assert box["width"] > 0
    assert abs(box["x"] * 2 + box["width"] - size["width"]) <= 2
    assert abs(box["y"] * 2 + box["height"] - size["height"]) <= 2
