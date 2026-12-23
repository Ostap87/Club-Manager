"""The home page "Головна": the greeting, the tiles, what matters today and the blocks."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.clock import club_today
from tests.api.conftest_b import club, disable_module, set_level
from tests.api.test_attendance import _session
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed, club_day

TODAY = club_day()
MONTHS = "січня лютого березня квітня травня червня липня серпня вересня жовтня листопада грудня"
ADMIN_TILES = [
    "/attendance",
    "/athletes/new",
    "/membership/new",
    "/messages/announcements",
    "/summary",  # the monthly summary: administrators and who may read it
]
# A fact and the block that says the same; birthdays have no block.
FACT_BLOCKS = {
    "trainings_today": "attendance_overview",
    "restricted": "restrictions_active",
    "tournaments_week": "upcoming_tournaments",
    "overweight": "weight_control",
}


def _home(client: TestClient) -> str:
    r = client.get("/?home=1")
    assert r.status_code == 200, r.text
    return r.text


def _main(html: str) -> str:
    return _block(html, '<main id="main"', "main")


def _block(html: str, marker: str, tag: str) -> str:
    start = html.index(marker)
    return html[start : html.index(f"</{tag}>", start)]


def _tiles(html: str) -> list[str]:
    return re.findall(r'data-tile="([^"]+)"', html)


def _facts(html: str) -> dict[str, str]:
    """Fact key -> its tile."""
    return {
        key: _block(html, f'data-home-fact="{key}"', "li")
        for key in re.findall(r'data-home-fact="([a-z_]+)"', html)
    }


def _shown(html: str) -> list[str]:
    return re.findall(r'aria-labelledby="w-([a-z_]+)"', html)


def _count(tile: str) -> int:
    found = re.search(r"tabular-nums[^>]*>(?:<a [^>]*>)?(\d+)", tile)
    assert found, tile
    return int(found.group(1))


def _blocks(client: TestClient, *keys: str) -> None:
    """Exactly these blocks on, as «Налаштувати головну» would save them."""
    r = client.put("/api/v1/dashboard/widgets", json={"enabled": list(keys)})
    assert r.status_code == 200, r.text


def _all_blocks(client: TestClient) -> None:
    _blocks(client, *(w["key"] for w in client.get("/api/v1/dashboard/widgets").json()))


def _new(client: TestClient, last: str, member_club: str, born: date) -> str:
    body = {
        "last_name": last,
        "first_name": "Тест",
        "birth_date": born.isoformat(),
        "member_club": member_club,
    }
    r = client.post("/api/v1/athletes", json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _born_today(client: TestClient, last: str, member_club: str, years: int) -> str:
    """``years`` is a multiple of 4, so the birth year is a leap year on 29 February."""
    return _new(client, last, member_club, date(TODAY.year - years, TODAY.month, TODAY.day))


def _not_born_today(client: TestClient, last: str, member_club: str) -> str:
    return _new(client, last, member_club, date(1995, TODAY.month % 12 + 1, 15))


def test_greeting_date_tiles_and_a_new_club(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    html = _home(admin_client)
    main = _main(html)
    assert f"Вітаємо, {seed.admin.display_name}" in _block(html, "<h1", "h1")
    today = club_today(db, seed.club.id)  # the club's day, not the server's
    date_line = _block(html, "data-home-date", "p")
    assert f'<time datetime="{today.isoformat()}">' in date_line
    assert MONTHS.split()[today.month - 1] in date_line
    # No card about who is signed in, and no second place with the role.
    assert "data-home-header" not in html and "Додати фото" not in main
    assert "Головний адміністратор" not in main
    # The four tiles in their order, in one grid.
    assert _tiles(html) == ADMIN_TILES
    grid = _block(html, "data-home-actions", "ul")
    assert 'data-count="5"' in grid and grid.count("<li") == 5
    assert "Написати оголошення" in grid and "tile-icon-first" in grid
    # A new club: the first steps above the tiles, the "no athletes" card instead of facts.
    assert main.index("data-home-first-steps") < main.index("data-home-actions")
    assert 'data-home-empty="no_athletes"' in main and "data-home-facts" not in main
    assert 'data-home-empty="no_access"' not in main


def test_what_matters_today(admin_client: TestClient) -> None:
    home_club = club(admin_client, "Південь")
    people = [_born_today(admin_client, f"Ювіляр{i}", home_club, 20 + 4 * i) for i in range(5)]
    hurt = _not_born_today(admin_client, "Травмований", home_club)
    for title in ("Коліно", "Плече"):  # two records, one person
        body: dict[str, Any] = {"title": title, "level": "no_training"}
        r = admin_client.post(f"/api/v1/athletes/{hurt}/restrictions", json=body)
        assert r.status_code == 201, r.text
    _session(admin_client, home_club, {hurt: "absent", people[0]: "present"})
    soon = (TODAY + timedelta(days=3)).isoformat()
    later = (TODAY + timedelta(days=20)).isoformat()
    ids = []
    for name, day in (("Kyiv Open", soon), ("Later Cup", later)):
        r = admin_client.post("/api/v1/tournaments", json={"name": name, "starts_on": day})
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    running = {
        "name": "Running Cup",
        "starts_on": (TODAY - timedelta(days=1)).isoformat(),
        "ends_on": (TODAY + timedelta(days=1)).isoformat(),
    }
    assert admin_client.post("/api/v1/tournaments", json=running).status_code == 201
    for tournament in ids:
        reg = {"tournament_id": tournament, "weight_class": "-70"}
        r = admin_client.post(f"/api/v1/athletes/{hurt}/registrations", json=reg)
        assert r.status_code == 201, r.text
    weigh = {"weight_kg": "73.5", "measured_on": TODAY.isoformat()}
    assert admin_client.post(f"/api/v1/athletes/{hurt}/weights", json=weigh).status_code == 201
    _blocks(admin_client)  # every block off: the facts say it all

    html = _home(admin_client)
    assert 'data-home-empty="no_athletes"' not in html
    facts = _facts(html)
    assert list(facts) == [
        "trainings_today",
        "restricted",
        "birthdays",
        "tournaments_week",
        "overweight",
    ]
    assert _count(facts["trainings_today"]) == 1
    assert 'href="/attendance/sessions"' in facts["trainings_today"]
    assert _count(facts["restricted"]) == 1 and facts["restricted"].count("Травмований") == 1
    assert f'href="/athletes/{hurt}?tab=health#restrictions"' in facts["restricted"]
    tile = facts["birthdays"]
    assert _count(tile) == 5 and "і ще 2" in tile
    assert "Ювіляр0" in tile and "(20)" in tile and "(24)" in tile and "Ювіляр3" not in tile
    assert f'href="/athletes/{people[0]}"' in tile
    week = facts["tournaments_week"]
    assert _count(week) == 2 and "Kyiv Open" in week and "Running Cup" in week
    assert "Later Cup" not in week
    over = facts["overweight"]
    assert _count(over) == 1 and over.count("(+3,5)") == 1
    assert f"/tournaments/{ids[0]}#weight" in over and ids[1] not in over


def test_a_block_on_the_page_hides_its_fact(admin_client: TestClient) -> None:
    home_club = club(admin_client, "Південь")
    _born_today(admin_client, "Ювіляр", home_club, 20)
    hurt = _not_born_today(admin_client, "Травмований", home_club)
    body = {"title": "Коліно", "level": "no_training"}
    assert admin_client.post(f"/api/v1/athletes/{hurt}/restrictions", json=body).status_code
    _session(admin_client, home_club, {hurt: "absent"})
    r = admin_client.post(
        "/api/v1/tournaments",
        json={"name": "Kyiv Open", "starts_on": (TODAY + timedelta(days=2)).isoformat()},
    )
    reg = {"tournament_id": r.json()["id"], "weight_class": "-70"}
    assert admin_client.post(f"/api/v1/athletes/{hurt}/registrations", json=reg).status_code
    weigh = {"weight_kg": "73.5", "measured_on": TODAY.isoformat()}
    assert admin_client.post(f"/api/v1/athletes/{hurt}/weights", json=weigh).status_code == 201

    _all_blocks(admin_client)
    html = _home(admin_client)
    assert set(FACT_BLOCKS.values()) <= set(_shown(html))
    assert set(_facts(html)) == {"birthdays"}  # the blocks say the rest
    for fact, widget in FACT_BLOCKS.items():
        others = [w for w in FACT_BLOCKS.values() if w != widget]
        _blocks(admin_client, *others)
        html = _home(admin_client)
        assert widget not in _shown(html)
        assert set(_facts(html)) == {fact, "birthdays"}, widget
        _all_blocks(admin_client)


def test_a_coach_gets_what_their_access_allows(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    mine = club(admin_client, "Південь", [seed.coach.id])
    other = club(admin_client, "Північ")
    own = _born_today(admin_client, "Свій", mine, 32)
    foreign = _born_today(admin_client, "Чужий", other, 32)
    _session(admin_client, mine, {own: "present"})
    _session(admin_client, other, {foreign: "present"})

    # No right at all: the "no access" card, and neither tiles nor facts.
    main = _main(_home(coach_client))
    assert 'data-home-empty="no_access"' in main
    assert "data-home-actions" not in main and "data-home-facts" not in main
    assert 'data-home-empty="quiet"' not in main

    # Read access gives the facts of the coach's own member clubs, no tiles.
    for resource in ("athlete.core", "attendance"):
        assert set_level(admin_client, seed, resource, "read") == 204
    _blocks(coach_client)
    html = _home(coach_client)
    assert "data-home-actions" not in html and "Швидкі дії" not in _main(html)
    assert 'data-home-empty="no_access"' not in html
    facts = _facts(html)
    assert list(facts) == ["trainings_today", "birthdays"]
    assert "Свій" in facts["birthdays"] and "Чужий" not in facts["birthdays"]
    assert f'href="/athletes/{own}"' in facts["birthdays"]

    # Attendance write alone: exactly one tile.
    assert set_level(admin_client, seed, "athlete.core", "none") == 204
    assert set_level(admin_client, seed, "attendance", "write") == 204
    html = _home(coach_client)
    assert _tiles(html) == ["/attendance"] and 'data-count="1"' in html

    # "Propose" is enough for a tile: the form then sends a proposal.
    assert set_level(admin_client, seed, "athlete.core", "propose") == 204
    assert _tiles(_home(coach_client)) == ["/attendance", "/athletes/new"]

    # A section hidden from the coach, or a module switched off, takes its parts along.
    ui_set(admin_client, "nav:/attendance", False, seed.coach.id)
    html = _home(coach_client)
    assert _tiles(html) == ["/athletes/new"] and list(_facts(html)) == ["birthdays"]
    ui_set(admin_client, "nav:/attendance", None, seed.coach.id)
    disable_module(admin_client, "attendance")
    html = _home(coach_client)
    assert _tiles(html) == ["/athletes/new"] and list(_facts(html)) == ["birthdays"]
    assert _tiles(_home(admin_client)) == ADMIN_TILES[1:]


def test_the_messages_module_off_takes_the_fourth_tile(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    assert set_level(admin_client, seed, "message", "write") == 204
    assert "/messages/announcements" in _tiles(_home(coach_client))
    disable_module(admin_client, "messages")
    assert _tiles(_home(admin_client)) == [t for t in ADMIN_TILES if not t.startswith("/messages")]
    assert "/messages/announcements" not in _tiles(_home(coach_client))


def test_no_link_on_the_home_page_repeats_a_tile(admin_client: TestClient) -> None:
    home_club = club(admin_client, "Південь")
    _not_born_today(admin_client, "Перший", home_club)
    _all_blocks(admin_client)
    main = _main(_home(admin_client))
    tiles = _tiles(main)
    assert tiles == ADMIN_TILES
    links = re.findall(r'href="([^"]+)"', main)
    for href in tiles:
        assert links.count(href) == 1, href  # the tile itself, nothing else
    attendance = _block(main, 'aria-labelledby="w-attendance_overview"', "section")
    assert 'href="/attendance/sessions"' in attendance


def test_every_block_header_has_one_link_style(admin_client: TestClient) -> None:
    home_club = club(admin_client, "Південь")
    _not_born_today(admin_client, "Перший", home_club)
    _all_blocks(admin_client)
    main = _main(_home(admin_client))
    blocks = main[main.index("home-blocks-h") :]
    assert "chevron-right" not in blocks
    assert blocks.count("block-link") >= 3
    # The bell says what is unread: the block of notifications does not repeat it.
    events = _block(blocks, 'aria-labelledby="w-notifications_upcoming"', "section")
    assert 'href="/notifications' not in events and "Непрочитаних" not in events


def test_a_quiet_day_says_so(admin_client: TestClient) -> None:
    home_club = club(admin_client, "Південь")
    _not_born_today(admin_client, "Перший", home_club)
    _blocks(admin_client)
    main = _main(_home(admin_client))
    assert 'data-home-empty="quiet"' in main and "data-home-facts" not in main
    assert "Налаштувати головну" in main


def test_facts_follow_widgets_and_links_follow_access(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    mine = club(admin_client, "Південь", [seed.coach.id])
    hurt = _not_born_today(admin_client, "Травмований", mine)
    far = _not_born_today(admin_client, "Чужий", club(admin_client, "Північ"))
    for person in (hurt, far):
        body = {"title": "Коліно", "level": "no_training"}
        r = admin_client.post(f"/api/v1/athletes/{person}/restrictions", json=body)
        assert r.status_code == 201, r.text
        weigh = {"weight_kg": "73.5", "measured_on": TODAY.isoformat()}
        assert (
            admin_client.post(f"/api/v1/athletes/{person}/weights", json=weigh).status_code == 201
        )
    soon = (TODAY + timedelta(days=3)).isoformat()
    r = admin_client.post("/api/v1/tournaments", json={"name": "Kyiv Open", "starts_on": soon})
    tournament = r.json()["id"]
    for person in (hurt, far):
        reg = {"tournament_id": tournament, "weight_class": "-70"}
        r = admin_client.post(f"/api/v1/athletes/{person}/registrations", json=reg)
        assert r.status_code == 201, r.text
    _blocks(admin_client)

    for resource in ("athlete.restriction", "athlete.results", "athlete.weight"):
        assert set_level(admin_client, seed, resource, "read") == 204
    _blocks(coach_client)
    facts = _facts(_home(coach_client))
    assert list(facts) == ["restricted", "overweight"]
    for tile in facts.values():
        assert "Травмований" in tile and "Чужий" not in tile and "<a " not in tile
    assert set_level(admin_client, seed, "athlete.weight", "none") == 204
    assert list(_facts(_home(coach_client))) == ["restricted"]
    assert set_level(admin_client, seed, "athlete.weight", "read") == 204

    for resource in ("athlete.core", "tournament"):
        assert set_level(admin_client, seed, resource, "read") == 204
    _blocks(coach_client)
    facts = _facts(_home(coach_client))
    assert f'href="/athletes/{hurt}?tab=health#restrictions"' in facts["restricted"]
    assert f'href="/tournaments/{tournament}#weight"' in facts["overweight"]
    assert "tournaments_week" in facts

    # The administrator hides a widget from the coach: its fact goes with it.
    for widget in ("restrictions_active", "weight_control", "upcoming_tournaments"):
        ui_set(admin_client, f"widget:{widget}", False, seed.coach.id)
    assert _facts(_home(coach_client)) == {}
    assert len(_facts(_home(admin_client))) == 3
    for widget in ("restrictions_active", "weight_control", "upcoming_tournaments"):
        ui_set(admin_client, f"widget:{widget}", None, seed.coach.id)
    ui_set(admin_client, "nav:/athletes", False, seed.coach.id)
    tile = _facts(_home(coach_client))["restricted"]
    assert "Травмований" in tile and "/athletes/" not in tile
