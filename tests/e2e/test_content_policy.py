"""No page needs more than the Content-Security-Policy allows: the browser itself reports
what it refused, on every page of the menu, the settings and the sheets for printing."""

from __future__ import annotations

import io

import pytest
from PIL import Image
from playwright.sync_api import Browser, Page

from tests.e2e.test_attendance import _api
from tests.e2e.test_attendance_scanner import CAMERA, _join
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


def test_the_cabinet_and_the_scanner_are_refused_nothing(
    page: Page, browser: Browser, live_server: str
) -> None:
    """The pages the menu of an administrator does not lead to: the family's cabinet with
    its forms for photos and the code for the entrance; the camera of the scanner."""
    login(page)
    card = {"last_name": "Кабінетна", "first_name": "Політика", "birth_date": "1995-05-05"}
    athlete = _api(page, "POST", "/api/v1/athletes?confirm_duplicate=true", card)["id"]
    accounts = f"/api/v1/athletes/{athlete}/account/invitations"
    invite = _api(page, "POST", accounts, {"relation": "self", "display_name": "Політика"})
    phone = _join(browser, live_server, str(invite["url"]), "e2e.policy", is_mobile=True)
    phone.add_init_script(LISTEN)
    addresses = ["/my"]
    for start in ("/my", "/my/documents", "/my/profile"):
        phone.goto(start)
        addresses += [a for a in phone.evaluate(LINKS) if a.startswith(("/my", "/account"))]
    for address in dict.fromkeys(addresses):
        phone.goto(address)
    assert len(set(addresses)) > 6
    phone.goto("/my")
    phone.locator(".topbar [data-entry-code-open]").click()
    phone.locator("dialog[data-entry-code]").wait_for()
    assert phone.evaluate("JSON.parse(sessionStorage.getItem('csp') || '[]')") == []
    phone.context.close()

    page.add_init_script(LISTEN)
    page.add_init_script(CAMERA)
    csrf = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    place = {"name": "Політичний", "color": "blue", "sort_order": "8", "csrf_token": csrf}
    page.request.post("/admin/member-clubs", form=place, max_redirects=0)
    for address in ("/me", "/coaches", "/admin/coaches"):
        page.goto(address)
    answer = page.goto("/attendance/scan")
    assert answer is not None and "camera=(self)" in answer.headers["permissions-policy"]
    page.wait_for_function("(document.querySelector('video') || {}).videoWidth > 0")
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
