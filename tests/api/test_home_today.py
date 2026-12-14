"""The home page "Сьогодні": who is signed in, shortcuts, and what matters today."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from fastapi.testclient import TestClient

from tests.api.conftest_b import athlete, club, disable_module, set_level
from tests.api.test_attendance import _session
from tests.api.test_profiles import _assign, _png
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed

TODAY = date.today()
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


def _born_today(client: TestClient, last: str, member_club: str, years: int) -> str:
    year = TODAY.year - years
    day = 28 if (TODAY.month, TODAY.day) == (2, 29) else TODAY.day
    body = {
        "last_name": last,
        "first_name": "Іменинник",
        "birth_date": date(year, TODAY.month, day).isoformat(),
        "member_club": member_club,
    }
    r = client.post("/api/v1/athletes", json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def test_header_shortcuts_and_a_quiet_day(admin_client: TestClient, seed: Seed) -> None:
    html = _home(admin_client)
    assert "<h1" in html and "Сьогодні" in html
    assert f'<time datetime="{TODAY.isoformat()}">' in html
    assert MONTHS.split()[TODAY.month - 1] in _block(html, "<time datetime", "time")
    header = _block(html, "data-home-header", "section")
    assert f"Вітаємо, {seed.admin.display_name}" in header and "Адміністратор" in header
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
    people = [_born_today(admin_client, f"Ювіляр{i}", home_club, 20 + i) for i in range(5)]
    hurt = athlete(admin_client, "Травмований", home_club)
    body: dict[str, Any] = {"title": "Коліно", "level": "no_training"}
    assert admin_client.post(f"/api/v1/athletes/{hurt}/restrictions", json=body).status_code == 201
    _session(admin_client, home_club, {hurt: "absent", people[0]: "present"})
    soon = (TODAY + timedelta(days=3)).isoformat()
    later = (TODAY + timedelta(days=20)).isoformat()
    ids = []
    for name, day in (("Kyiv Open", soon), ("Later Cup", later)):
        r = admin_client.post("/api/v1/tournaments", json={"name": name, "starts_on": day})
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    reg = {"tournament_id": ids[0], "weight_class": "-70"}
    assert admin_client.post(f"/api/v1/athletes/{hurt}/registrations", json=reg).status_code == 201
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
    assert _count(facts["restricted"]) == 1 and "Травмований" in facts["restricted"]
    assert f'href="/athletes/{hurt}?tab=health#restrictions"' in facts["restricted"]
    # Five birthdays: three are named with the age they turn, the rest is counted.
    tile = facts["birthdays"]
    assert _count(tile) == 5 and "і ще 2" in tile
    assert "Ювіляр0" in tile and "(20)" in tile and "Ювіляр3" not in tile
    assert f'href="/athletes/{people[0]}"' in tile
    # Only the tournament within a week; the athlete above the class limit by name.
    assert _count(facts["tournaments_week"]) == 1 and "Kyiv Open" in facts["tournaments_week"]
    assert "Later Cup" not in facts["tournaments_week"]
    over = facts["overweight"]
    assert _count(over) == 1 and "+3,5" in over and f"/tournaments/{ids[0]}#weight" in over


def test_a_coach_gets_what_their_access_allows(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    mine = club(admin_client, "Південь", [seed.coach.id])
    other = club(admin_client, "Північ")
    _born_today(admin_client, "Свій", mine, 30)
    _born_today(admin_client, "Чужий", other, 30)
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
