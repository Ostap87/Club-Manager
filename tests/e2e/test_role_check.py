"""What the joint check of every role on a phone found (release 1.4.0): names cut in the
middle, cards without padding, back links on two lines, small touch targets."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.conftest import server_day
from tests.e2e.test_attendance import _api
from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e

OVERFLOW = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
WHOLE = "e => e.scrollWidth <= e.clientWidth + 1 && e.scrollHeight <= e.clientHeight + 4"
WIDE = """() => [...document.querySelectorAll('main table')].filter(t => t.checkVisibility()
  && t.parentElement.scrollWidth > t.parentElement.clientWidth + 1).length"""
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


def test_a_closed_row_of_the_athlete_form_sends_what_it_holds(phone: Page) -> None:
    last = f"Згорнутий{phone.viewport_size['width']}"  # type: ignore[index]
    url = create_athlete(phone, last, "Тест", "1996-05-06")
    phone.goto(f"{url}/edit")
    assert phone.evaluate("document.documentElement.scrollHeight / innerHeight") < 3
    notes = phone.locator("#g-notes")
    expect(notes).not_to_have_attribute("open", "")
    notes.locator("summary").tap()
    phone.fill("#f-notes", "Лівша")
    expect(notes.locator("[data-fold-filled]")).to_be_visible()
    notes.locator("summary").tap()
    expect(phone.locator("#f-notes")).to_be_hidden()
    phone.locator("[data-save-bar] button[type=submit]").first.tap()
    expect(phone).not_to_have_url(re.compile("/edit"))
    phone.goto(f"{url}/edit")
    expect(phone.locator("#f-notes")).to_have_value("Лівша")
    expect(notes.locator("[data-fold-filled]")).to_be_visible()
    assert phone.evaluate(OVERFLOW) <= 0


def test_a_minor_opens_the_rows_with_required_fields(phone: Page) -> None:
    phone.goto("/athletes/new")
    needed = [phone.locator("#g-emergency"), phone.locator("#parents")]
    for row in needed:
        expect(row).not_to_have_attribute("open", "")
    phone.fill("#f-birth_date", server_day().replace(day=1).isoformat())
    for row in needed:
        expect(row).to_have_attribute("open", "")
    # Closed again and refused by the browser itself: the row opens, the reason has a place.
    needed[0].locator("summary").tap()
    phone.evaluate("document.querySelector('#f-emergency_name').checkValidity()")
    expect(needed[0]).to_have_attribute("open", "")
    # Closed again after the server refused: the link of the summary opens it too.
    phone.fill("#f-last_name", "Малий")
    phone.fill("#f-first_name", "Тест")
    phone.locator("[data-save-bar] button[type=submit]").first.tap()
    expect(phone.locator("[data-error-summary]")).to_be_focused()
    needed[0].locator("summary").tap()
    phone.locator("[data-error-link=emergency_name]").tap()
    expect(phone.locator("#f-emergency_name")).to_be_focused()


def test_the_button_opens_the_folded_form_of_a_tournament(phone: Page) -> None:
    day = (server_day() + timedelta(days=20)).isoformat()
    _api(phone, "POST", "/api/v1/tournaments", {"name": NAME, "starts_on": day})
    phone.goto("/tournaments")
    form = phone.locator("#new-t")
    expect(form).not_to_have_attribute("open", "")
    for _ in range(2):  # and again after the row was closed: the address is the same
        phone.locator("[data-guide=tournament-add]").tap()
        expect(phone.locator("#new-name")).to_be_visible()
        form.locator("summary").tap()
        expect(phone.locator("#new-name")).to_be_hidden()


def test_the_tables_of_a_team_and_a_tournament_need_no_scrolling(phone: Page) -> None:
    url = create_athlete(phone, "Табличенко", f"Лев{phone.viewport_size['width']}", "1996-05-06")  # type: ignore[index]
    kid = url.rsplit("/", 1)[1]
    day = (server_day() + timedelta(days=20)).isoformat()
    team = _api(phone, "POST", "/api/v1/teams", {"name": NAME, "starts_on": day})["id"]
    _api(phone, "POST", f"/api/v1/teams/{team}/members", {"athlete_ids": [kid]})
    cup = _api(phone, "POST", "/api/v1/tournaments", {"name": NAME, "starts_on": day})["id"]
    entry = {"tournament_id": cup, "weight_class": "-70"}
    _api(phone, "POST", f"/api/v1/athletes/{kid}/registrations", entry)
    # Who has to be weighed stands with the field open.
    phone.goto(f"/tournaments/{cup}")
    expect(phone.locator("[data-weight-control] [name=weight_kg]")).to_be_visible()
    assert phone.evaluate(WIDE) == 0
    phone.goto(f"/teams/{team}")
    row = phone.locator("[data-member]")
    boxes = row.locator("[data-cell-box]")
    expect(boxes.first).to_be_hidden()
    row.locator(".row-toggle summary").tap()
    # Any place of the cell ticks the box, and the row stays open after the change.
    for name in ("travels", "needs_accommodation"):
        box = row.locator(f"[name={name}]")
        was = box.is_checked()
        whole = row.locator(f"td:has([name={name}])")
        whole.evaluate("e => e.scrollIntoView({block: 'center'})")
        cell = whole.bounding_box()
        assert cell is not None and cell["height"] >= 44 and cell["width"] >= 44
        with phone.expect_response(re.compile(r"/members/")):
            phone.touchscreen.tap(cell["x"] + cell["width"] - 6, cell["y"] + cell["height"] - 6)
        expect(row.locator(f"[name={name}]")).to_be_checked(checked=not was)
        expect(row.locator(f"[name={name}]")).to_be_visible()
    assert phone.evaluate(WIDE) == 0 and phone.evaluate(OVERFLOW) <= 0


@pytest.mark.parametrize(
    "path",
    ["/admin/coaches", "/admin/weight-categories", "/admin/notifications", "/admin/2fa"],
)
def test_the_tables_of_the_settings_need_no_scrolling(phone: Page, path: str) -> None:
    phone.goto(path)
    phone.evaluate("document.querySelectorAll('main .row-toggle').forEach(d => d.open = true)")
    assert phone.evaluate(WIDE) == 0
    assert phone.evaluate(OVERFLOW) <= 0
