"""What the joint check of every role on a phone found (release 1.4.0): names cut in the
middle, cards without padding, back links on two lines, small touch targets."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page

from tests.e2e.conftest import server_day
from tests.e2e.test_attendance import _api
from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e

OVERFLOW = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
WHOLE = "e => e.scrollWidth <= e.clientWidth + 1 && e.scrollHeight <= e.clientHeight + 4"
NAME = "Відкритий чемпіонат області серед юніорів і дорослих"


@pytest.fixture(params=[390, 320])
def phone(browser: Browser, base_url: str, request: pytest.FixtureRequest) -> Iterator[Page]:
    context = browser.new_context(
        base_url=base_url,
        viewport={"width": request.param, "height": 844},
        is_mobile=True,
        has_touch=True,
        locale="uk-UA",
        reduced_motion="reduce",
    )
    page = context.new_page()
    login(page)
    yield page
    context.close()


def test_long_names_are_whole_and_the_way_back_is_one_line(phone: Page) -> None:
    day = (server_day() + timedelta(days=20)).isoformat()
    team = _api(phone, "POST", "/api/v1/teams", {"name": NAME, "starts_on": day, "ends_on": day})
    phone.goto("/teams")
    name = phone.locator(f"[data-team='{team['id']}']").get_by_text(NAME)
    assert name.evaluate(WHOLE)
    phone.goto(f"/teams/{team['id']}")
    back = phone.locator("a.breadcrumb[href='/teams']").bounding_box()
    assert back is not None and back["height"] <= 24
    assert phone.evaluate(OVERFLOW) <= 0


def test_an_injury_is_read_whole_and_stays_inside_the_card(phone: Page) -> None:
    url = create_athlete(phone, "Обмеженко", f"Ніна{phone.viewport_size['width']}", "1996-05-06")  # type: ignore[index]
    until = (server_day() + timedelta(days=9)).isoformat()
    title = "Розтягнення зв'язок правого коліна після падіння"
    body = {"title": title, "level": "limited", "since": server_day().isoformat(), "until": until}
    _api(phone, "POST", f"/api/v1{url[url.index('/athletes/') :]}/restrictions", body)
    phone.goto(f"{url}?tab=health")
    phone.evaluate("document.getElementById('restrictions').open = true")
    assert phone.locator("#restrictions").get_by_text(title).first.evaluate(WHOLE)
    # The mark in the head of the card ends before the card does.
    inside = """() => { const c = document.getElementById('profile-name').closest('.card');
      const edge = c.getBoundingClientRect().right;
      const chips = [...c.querySelectorAll(".chip")];
      return chips.every(x => x.getBoundingClientRect().right < edge) }"""
    assert phone.evaluate(inside)


def test_help_cards_have_padding_and_the_mark_of_the_club_is_easy_to_hit(phone: Page) -> None:
    phone.goto("/help")
    card = phone.locator("[data-manual-chapter]").first
    assert card.evaluate("e => parseFloat(getComputedStyle(e).paddingLeft)") >= 12
    mark = phone.locator(".topbar-brand").bounding_box()
    assert mark is not None and mark["height"] >= 44
    # The blocks of the athlete's card keep their own head and body.
    phone.goto(create_athlete(phone, "Блокова", f"Ніна{int(mark['width'])}", "1995-05-06"))
    block = phone.locator("details.card.block").first
    assert block.evaluate("e => parseFloat(getComputedStyle(e).paddingLeft)") == 0


def test_without_a_chosen_chat_a_phone_shows_no_empty_half(phone: Page) -> None:
    phone.goto("/messages")
    assert not phone.locator("[data-message-thread]").is_visible()
    phone.set_viewport_size({"width": 1280, "height": 800})
    assert phone.locator("[data-message-thread]").is_visible()


def test_help_opens_as_a_list_of_sections(phone: Page) -> None:
    phone.goto("/help")
    assert phone.evaluate("document.documentElement.scrollHeight / innerHeight") <= 2
    section = phone.locator("[data-manual-section]").first
    chapter = section.locator("[data-manual-chapter]").first
    assert not chapter.is_visible()
    section.locator("summary").tap()
    chapter.wait_for(state="visible")
    assert phone.evaluate(OVERFLOW) <= 0


def test_a_notice_takes_the_width_of_the_phone(phone: Page, e2e_data: Path) -> None:
    """The button «Відкрити» stood beside the text and left it a column of two words."""
    with closing(sqlite3.connect(e2e_data / "scm.db", timeout=20)) as db, db:
        user, club = db.execute("select user_id, club_id from user_club limit 1").fetchone()
        db.execute(
            "insert or replace into notification"
            " (id, club_id, user_id, kind, title, body, link, created_at)"
            " values (?, ?, ?, 'reminder', 'Абонемент закінчується', 'Діє до суботи',"
            " '/membership', datetime('now'))",
            ("N" * 26, club, user),
        )
    phone.goto("/notifications")
    text = phone.locator("[data-notice-text]").first.bounding_box()
    assert text is not None and text["width"] >= 200
    opener = phone.locator("form[action$='/read'] button").first.bounding_box()
    assert opener is not None and opener["y"] >= text["y"] + text["height"]
    assert phone.evaluate(OVERFLOW) <= 0


def test_the_name_of_a_lesson_section_is_read_while_it_is_edited(phone: Page) -> None:
    """The buttons of the row left the field a width of one word."""
    name = f"Захист від проходів {phone.viewport_size['width']}"  # type: ignore[index]
    _api(phone, "POST", "/api/v1/lesson-sections", {"name": name})
    phone.goto("/lessons")
    field = phone.locator(f"[data-section-edit] input[name=name][value='{name}']")
    assert field.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    assert phone.evaluate(OVERFLOW) <= 0


def test_no_word_of_the_card_is_broken_on_the_narrowest_phone(phone: Page) -> None:
    """The surname, the dates and the names of events stood in letters, one under another."""
    first = f"Левко{phone.viewport_size['width']}"  # type: ignore[index]
    url = create_athlete(phone, "Александренко", first, "2005-05-06")
    day = server_day().isoformat()
    kid = url.rsplit("/", 1)[1]
    result = {"event_name": "Відкритий чемпіонат", "event_date": day, "place": 1}
    _api(phone, "POST", f"/api/v1/athletes/{kid}/results", result)
    broken = r"""() => { const out = [], range = document.createRange();
      const walk = document.createTreeWalker(document.querySelector('main'), NodeFilter.SHOW_TEXT);
      while (walk.nextNode()) { const n = walk.currentNode;
        if (!n.parentElement.checkVisibility()) continue;
        for (const m of n.data.matchAll(/[\p{L}\d.]{4,}/gu)) {
          range.setStart(n, m.index); range.setEnd(n, m.index + m[0].length);
          if (new Set([...range.getClientRects()].map(r => Math.round(r.top))).size > 1)
            out.push(m[0]) } }
      return out }"""
    for tab in ("overview", "competitions", "history"):
        phone.goto(f"{url}?tab={tab}")
        phone.evaluate("document.querySelectorAll('main details').forEach(d => d.open = true)")
        assert phone.evaluate(broken) == [], tab
        assert phone.evaluate(OVERFLOW) <= 0, tab


def test_the_settings_fit_the_narrowest_phone(phone: Page) -> None:
    """Long names of server settings pushed two pages wider than the screen."""
    for path in ("/admin/notifications", "/admin/cloud"):
        phone.goto(path)
        assert phone.evaluate(OVERFLOW) <= 0, path


def test_the_menu_closes_by_a_button_of_full_size(phone: Page) -> None:
    """A long name of the club pressed the cross to a third of its width."""
    phone.goto("/athletes")
    phone.evaluate(
        "document.querySelector('#sidebar [data-nav-close]').previousElementSibling"
        ".querySelector('span:last-child').textContent = 'Спортивний клуб єдиноборств'"
    )
    phone.locator("[aria-controls='sidebar']").last.tap()
    cross = phone.locator("[data-nav-close]")
    cross.wait_for(state="visible")
    assert cross.evaluate("e => e.offsetWidth") >= 44


def test_the_button_under_the_filters_is_whole(phone: Page) -> None:
    phone.goto("/athletes")
    phone.locator("[data-filter-toggle]").first.tap()
    button = phone.locator(".filter-sheet-foot [data-filter-close]")
    button.wait_for(state="visible")
    box = button.bounding_box()
    width = phone.evaluate("innerWidth")
    assert box is not None and box["x"] >= 0 and box["x"] + box["width"] <= width
    assert button.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
