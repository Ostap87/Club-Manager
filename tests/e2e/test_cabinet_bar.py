"""The bar at the bottom of a phone: no word of a label is broken, in the cabinet of an
athlete and with the longest names of the menu, down to 320 px."""

from __future__ import annotations

from datetime import date

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.conftest import server_day
from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e

PASSWORD = "Cabinet-Bar-Pass-2026"
# The longest words the bar may show: any entry of the menu gets there when it is pinned.
LONGEST = ["Адміністратор", "Повідомлення", "Відвідуваність", "Спорядження"]

# Words of the labels that stand on more than one line; the part of a place the longest word
# leaves free; the smallest place; sideways scroll.
LOOK = """async (style) => {
  document.documentElement.dataset.style = style;
  document.body.getBoundingClientRect();  // the layout asks for the fonts of the style
  await document.fonts.ready;
  const broken = [];
  let room = 1;
  for (const label of document.querySelectorAll('.bottom-nav-label')) {
    const node = label.firstChild;
    if (!label.offsetHeight) continue;
    for (const word of node.data.matchAll(/\\S+/g)) {
      const range = document.createRange();
      range.setStart(node, word.index);
      range.setEnd(node, word.index + word[0].length);
      const lines = new Set([...range.getClientRects()].map((r) => Math.round(r.top)));
      if (lines.size > 1) broken.push(word[0]);
      const place = label.closest('.bottom-nav-item').clientWidth;
      room = Math.min(room, 1 - range.getBoundingClientRect().width / place);
    }
  }
  const places = [...document.querySelectorAll('.bottom-nav-item')]
    .map((e) => e.getBoundingClientRect()).filter((r) => r.width);
  return {
    broken,
    room,
    width: Math.min(...places.map((r) => r.width)),
    height: Math.min(...places.map((r) => r.height)),
    wide: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def _check(page: Page, screen: int) -> None:
    for style in ("classic", "minimal", "business", "contrast"):
        seen = page.evaluate(LOOK, style)
        where = (screen, style, seen)
        assert seen["broken"] == [], where
        assert seen["room"] >= 0.02, where  # systems round the widths of letters differently
        assert seen["width"] >= 44 and seen["height"] >= 44, where
        assert seen["wide"] <= 0, where


def test_the_labels_of_the_bar_are_whole(page: Page, browser: Browser, base_url: str) -> None:
    login(page)
    url = create_athlete(page, "Нижній", "Рядок", date(server_day().year - 20, 3, 3).isoformat())
    r = page.request.post(
        f"/api/v1/athletes/{url.rsplit('/', 1)[-1]}/account/invitations",
        data={"relation": "self", "display_name": "Рядок"},
        headers={"X-CSRF-Token": page.request.get("/api/v1/auth/me").json()["csrf_token"]},
    )
    assert r.status == 201, r.text()
    context = browser.new_context(
        base_url=base_url,
        viewport={"width": 360, "height": 740},
        device_scale_factor=3,  # as a phone draws: widths are not rounded to whole pixels
        is_mobile=True,
        has_touch=True,
    )
    try:
        cabinet = context.new_page()
        cabinet.goto("/invite/" + r.json()["url"].rsplit("/", 1)[-1])
        cabinet.fill("#f-username", "e2e-cabinet-bar")
        cabinet.fill("#f-password", PASSWORD)
        cabinet.fill("#f-password2", PASSWORD)
        cabinet.locator("form button[type=submit]").last.click()
        cabinet.wait_for_load_state("networkidle")
        cabinet.goto("/my")
        labels = cabinet.locator("[data-bottom-nav] a .bottom-nav-label")
        expect(labels.filter(has_text="Повідомлення")).to_be_visible()
        for screen in (360, 320):
            cabinet.set_viewport_size({"width": screen, "height": 740})
            _check(cabinet, screen)
        # The other names, all long ones at once.
        for i, word in enumerate(LONGEST):
            labels.nth(i).evaluate("(e, word) => { e.textContent = word }", word)
        for screen in (360, 320):
            cabinet.set_viewport_size({"width": screen, "height": 740})
            _check(cabinet, screen)
    finally:
        context.close()
