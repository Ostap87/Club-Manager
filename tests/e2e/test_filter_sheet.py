"""The filters of the athlete list on a phone: a sheet as large as the screen whose close
button and "done" button stay reachable however many member clubs the club has (the
clubs' row scrolls sideways and must not widen the page), with the keyboard and the
page held while it is open."""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator

import pytest
from playwright.sync_api import Browser, BrowserContext, Page, expect

from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

CLUBS = 25
OVERFLOW = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
PAGE_HELD = "getComputedStyle(document.documentElement).overflowY === 'hidden'"
OPEN = re.compile(r"\bis-open\b")
SHEET = "Sheet club"


@pytest.fixture
def phone(browser: Browser, base_url: str) -> Iterator[BrowserContext]:
    context = browser.new_context(
        base_url=base_url,
        viewport={"width": 360, "height": 640},
        is_mobile=True,
        has_touch=True,
        locale="uk-UA",
    )
    yield context
    context.close()


@pytest.fixture
def many_clubs(phone: BrowserContext) -> Iterator[Page]:
    """A signed-in phone page and many member clubs; the clubs are removed afterwards,
    so the other tests of the shared server see only the clubs they made themselves."""
    page = phone.new_page()
    login(page)
    token = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    tag = uuid.uuid4().hex[:6]
    names = {f"{SHEET} {tag} {n:02d}" for n in range(CLUBS)}
    for name in sorted(names):
        made = page.request.post(
            "/admin/member-clubs",
            form={"name": name, "color": "blue", "sort_order": "9", "csrf_token": token},
            max_redirects=0,
        )
        assert made.status in (200, 303), made.status
    ids = [c["id"] for c in page.request.get("/api/v1/member-clubs").json() if c["name"] in names]
    assert len(ids) == CLUBS
    try:
        yield page
    finally:
        for club_id in ids:
            page.request.post(
                f"/admin/member-clubs/{club_id}/delete",
                form={"csrf_token": token},
                max_redirects=0,
            )
        left = page.request.get("/api/v1/member-clubs").json()
        assert not [c for c in left if c["name"] in names]


def _in_view(page: Page, selector: str) -> None:
    """The element is wholly on the screen the user sees."""
    box = page.locator(selector).bounding_box()
    assert box is not None
    width, height = page.evaluate("[visualViewport.width, visualViewport.height]")
    assert box["x"] >= 0 and box["y"] >= 0, box
    assert box["x"] + box["width"] <= width + 1, box
    assert box["y"] + box["height"] <= height + 1, box


def test_sheet_stays_usable_with_many_clubs(many_clubs: Page) -> None:
    page = many_clubs
    page.goto("/athletes")
    panel = page.locator("[data-filter-panel]")
    toggle = page.locator("[data-filter-toggle]")
    close = panel.locator(".filter-sheet-head [data-filter-close]")
    done = panel.locator(".filter-sheet-foot [data-filter-close]")

    # Every club is in the row (with the clubs other tests made), which scrolls by
    # itself: the page keeps the phone's width and the bottom bar stays on the screen.
    expect(page.locator("[data-club-switch] label", has_text=SHEET)).to_have_count(CLUBS)
    assert page.evaluate(OVERFLOW) <= 1
    _in_view(page, "[data-bottom-nav]")

    # Open: the sheet takes the screen, no more; the focus goes into it, the page is held.
    toggle.click()
    expect(panel).to_have_class(OPEN)
    expect(close).to_be_focused()
    assert page.evaluate(PAGE_HELD)
    assert panel.evaluate("(p) => p.getBoundingClientRect().height") <= 640 + 1
    _in_view(page, ".filter-sheet-head [data-filter-close]")
    _in_view(page, ".filter-sheet-foot [data-filter-close]")
    # Scrolled to its end, the head and the foot are still there.
    panel.evaluate("(p) => p.scrollTo(0, p.scrollHeight)")
    _in_view(page, ".filter-sheet-head [data-filter-close]")
    _in_view(page, ".filter-sheet-foot [data-filter-close]")

    # The close button takes a real click (nothing lies over it); the focus returns.
    close.click()
    expect(panel).not_to_have_class(OPEN)
    expect(toggle).to_be_focused()
    assert not page.evaluate(PAGE_HELD)

    # Escape closes it too.
    toggle.click()
    expect(panel).to_have_class(OPEN)
    page.keyboard.press("Escape")
    expect(panel).not_to_have_class(OPEN)
    assert not page.evaluate(PAGE_HELD)

    # A filter chosen in the sheet holds; "done" closes it.
    toggle.click()
    panel.locator("label.pill:has(input[name=status][value=active])").click()
    expect(page).to_have_url(re.compile(r"/athletes\?.*status=active"))
    done.click()
    expect(panel).not_to_have_class(OPEN)
    expect(page.locator("[data-filter-chips] [data-filter-remove]")).to_have_count(1)
    assert page.evaluate(OVERFLOW) <= 1


def test_turned_phone_gives_the_page_back(many_clubs: Page) -> None:
    page = many_clubs
    page.goto("/athletes")
    panel = page.locator("[data-filter-panel]")
    page.locator("[data-filter-toggle]").click()
    expect(panel).to_have_class(OPEN)
    assert page.evaluate(PAGE_HELD)

    # Landscape: the open panel is a card in the page, which scrolls and answers again.
    page.set_viewport_size({"width": 740, "height": 360})
    page.wait_for_function("getComputedStyle(document.documentElement).overflowY !== 'hidden'")
    assert panel.evaluate("(p) => getComputedStyle(p).position") == "static"
    page.locator("#q").fill("x")
    expect(page).to_have_url(re.compile(r"/athletes\?.*q=x"))
    assert page.evaluate(OVERFLOW) <= 1

    # Back to portrait: the open panel is a sheet again, closed by its own button.
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_function(PAGE_HELD)
    _in_view(page, ".filter-sheet-head [data-filter-close]")
    _in_view(page, ".filter-sheet-foot [data-filter-close]")
    panel.locator(".filter-sheet-head [data-filter-close]").click()
    expect(panel).not_to_have_class(OPEN)
    assert not page.evaluate(PAGE_HELD)
