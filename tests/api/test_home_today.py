"""The home page "Головна": who is signed in, shortcuts, and what matters today."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.clock import club_today
from tests.api.conftest_b import club, disable_module, set_level
from tests.api.test_attendance import _session
from tests.api.test_profiles import _assign, _png
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed, club_day

TODAY = club_day()
MONTHS = "січня лютого березня квітня травня червня липня серпня вересня жовтня листопада грудня"


def _home(client: TestClient) -> str:
    r = client.get("/")
    assert r.status_code == 200, r.text
    return r.text


def _block(html: str, marker: str, tag: str) -> str:
    start = html.index(marker)
    return html[start : html.index(f"</{tag}>", start)]


def _actions(html: str) -> list[str]:
    if "data-home-actions" not in html:
        return []
    return re.findall(r'href="([^"]+)"', _block(html, "data-home-actions", "div"))


def _facts(html: str) -> dict[str, str]:
    """Fact key -> its tile."""
    return {
        key: _block(html, f'data-home-fact="{key}"', "li")
        for key in re.findall(r'data-home-fact="([a-z_]+)"', html)
    }


def _count(tile: str) -> int:
    found = re.search(r"tabular-nums[^>]*>(?:<a [^>]*>)?(\d+)", tile)
    assert found, tile
    return int(found.group(1))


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


def test_header_shortcuts_and_a_quiet_day(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    html = _home(admin_client)
    assert "<h1" in html and "Головна" in html
    today = club_today(db, seed.club.id)  # the club's day, not the server's
    assert f'<time datetime="{today.isoformat()}">' in html
    assert MONTHS.split()[today.month - 1] in _block(html, "<time datetime", "time")
    header = _block(html, "data-home-header", "section")
    assert f"Вітаємо, {seed.admin.display_name}" in header
    assert "Головний адміністратор" in header  # the seeded admin is the superadmin
    assert 'href="/me"' in header and "Додати фото" in header and "data-home-photo" not in header
    # What an administrator does most: attendance first, then a new athlete, a membership.
    assert _actions(html) == ["/attendance", "/athletes/new", "/membership/new"]
    assert "data-home-facts" not in html  # nothing to report yet

    # The photo and the coach card of the profile appear in the header.
    r = admin_client.put(
        "/api/v1/profiles/me/photo", files={"file": ("me.png", _png(), "image/png")}
    )
    assert r.status_code == 200, r.text
    home_club = club(admin_client, "Південь")
    _assign(admin_client, seed.admin.id, home_club)
    header = _block(_home(admin_client), "data-home-header", "section")
    assert "data-home-photo" in header and "size=thumb" in header and "Додати фото" not in header
    assert "Південь" in header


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
    # Under way since yesterday: still this week's tournament.
    running = {
        "name": "Running Cup",
        "starts_on": (TODAY - timedelta(days=1)).isoformat(),
        "ends_on": (TODAY + timedelta(days=1)).isoformat(),
    }
    assert admin_client.post("/api/v1/tournaments", json=running).status_code == 201
    for tournament in ids:  # entered twice above the limit: one person to name
        reg = {"tournament_id": tournament, "weight_class": "-70"}
        r = admin_client.post(f"/api/v1/athletes/{hurt}/registrations", json=reg)
        assert r.status_code == 201, r.text
    weigh = {"weight_kg": "73.5", "measured_on": TODAY.isoformat()}
    assert admin_client.post(f"/api/v1/athletes/{hurt}/weights", json=weigh).status_code == 201

    facts = _facts(_home(admin_client))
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
    # Five birthdays: three are named with the age they turn, the rest is counted.
    tile = facts["birthdays"]
    assert _count(tile) == 5 and "і ще 2" in tile
    assert "Ювіляр0" in tile and "(20)" in tile and "(24)" in tile and "Ювіляр3" not in tile
    assert f'href="/athletes/{people[0]}"' in tile
    # Only the tournament within a week; the athlete above the class limit by name.
    week = facts["tournaments_week"]
    assert _count(week) == 2 and "Kyiv Open" in week and "Running Cup" in week
    assert "Later Cup" not in week
    over = facts["overweight"]
    assert _count(over) == 1 and over.count("(+3,5)") == 1
    assert f"/tournaments/{ids[0]}#weight" in over and ids[1] not in over  # the nearest one


def test_a_coach_gets_what_their_access_allows(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    mine = club(admin_client, "Південь", [seed.coach.id])
    other = club(admin_client, "Північ")
    own = _born_today(admin_client, "Свій", mine, 32)
    _born_today(admin_client, "Чужий", other, 32)
    _session(admin_client, mine, {})
    _session(admin_client, other, {})

    # No access to anything: the header only.
    html = _home(coach_client)
    assert "data-home-header" in html and "Тренер" in _block(html, "data-home-header", "section")
    assert _actions(html) == [] and _facts(html) == {}

    # Read access gives the facts of the coach's own member clubs, no shortcuts.
    for resource in ("athlete.core", "attendance"):
        assert set_level(admin_client, seed, resource, "read") == 204
    html = _home(coach_client)
    facts = _facts(html)
    assert list(facts) == ["trainings_today", "birthdays"] and _actions(html) == []
    assert _count(facts["trainings_today"]) == 1
    assert "Свій" in facts["birthdays"] and "Чужий" not in facts["birthdays"]
    assert f'href="/athletes/{own}"' in facts["birthdays"]

    # "Propose" is enough for a shortcut: the form then sends a proposal.
    assert set_level(admin_client, seed, "athlete.core", "propose") == 204
    assert set_level(admin_client, seed, "attendance", "write") == 204
    assert _actions(_home(coach_client)) == ["/attendance", "/athletes/new"]

    # A section hidden from the coach, or a module switched off, takes its parts along.
    ui_set(admin_client, "nav:/attendance", False, seed.coach.id)
    html = _home(coach_client)
    assert _actions(html) == ["/athletes/new"] and list(_facts(html)) == ["birthdays"]
    ui_set(admin_client, "nav:/attendance", None, seed.coach.id)
    disable_module(admin_client, "attendance")
    html = _home(coach_client)
    assert _actions(html) == ["/athletes/new"] and list(_facts(html)) == ["birthdays"]
    assert _actions(_home(admin_client)) == ["/athletes/new", "/membership/new"]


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

    # Health and weights only, no profiles and no tournaments: the coach's own athlete is
    # named, as plain text, because no page behind the name would open.
    for resource in ("athlete.restriction", "athlete.results", "athlete.weight"):
        assert set_level(admin_client, seed, resource, "read") == 204
    facts = _facts(_home(coach_client))
    assert list(facts) == ["restricted", "overweight"]
    for tile in facts.values():
        assert "Травмований" in tile and "Чужий" not in tile and "<a " not in tile
    # Without access to weights the weight tile goes.
    assert set_level(admin_client, seed, "athlete.weight", "none") == 204
    assert list(_facts(_home(coach_client))) == ["restricted"]
    assert set_level(admin_client, seed, "athlete.weight", "read") == 204

    # With profiles and tournaments the names lead somewhere.
    for resource in ("athlete.core", "tournament"):
        assert set_level(admin_client, seed, resource, "read") == 204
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
    # The athletes section hidden: names stay, the links into it do not.
    ui_set(admin_client, "nav:/athletes", False, seed.coach.id)
    tile = _facts(_home(coach_client))["restricted"]
    assert "Травмований" in tile and "/athletes/" not in tile
