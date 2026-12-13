"""Quick athlete search: the box in the top bar and GET /athletes/quick."""

from __future__ import annotations

import re

from fastapi.testclient import TestClient

from tests.api.conftest_b import athlete, club, disable_module
from tests.api.test_admin import set_level
from tests.conftest import Seed

ITEM = re.compile(r'<a href="/athletes/([0-9A-Z]{26})" class="quick-item')


def _quick(client: TestClient, q: str) -> str:
    r = client.get("/athletes/quick", params={"q": q})
    assert r.status_code == 200, r.text
    return r.text


def test_box_and_dialog_are_on_every_page_for_those_who_read_athletes(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    for path in ("/", "/account/password", "/admin/users"):
        html = admin_client.get(path).text
        assert "data-quick-search-open" in html and '<dialog id="quick-search"' in html, path
        assert html.count('id="quick-search"') == 1
    # A coach without access to athletes has neither the box nor the dialog.
    body = {"user_id": seed.coach.id, "preset": "none"}
    assert admin_client.post("/api/v1/admin/permissions/preset", json=body).status_code == 200
    html = coach_client.get("/").text
    assert "data-quick-search-open" not in html and 'id="quick-search"' not in html
    assert coach_client.get("/athletes/quick", params={"q": "аб"}).status_code == 403
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    assert "data-quick-search-open" in coach_client.get("/").text


def test_results_match_name_parts_and_link_to_the_profile(admin_client: TestClient) -> None:
    north = club(admin_client, "Північ")
    a1 = athlete(admin_client, "Шевченко", north, first="Тарас")
    a2 = athlete(admin_client, "Шевчук", north, first="Оля")
    athlete(admin_client, "Коваль", north, first="Іван")
    assert ITEM.findall(_quick(admin_client, "шевч")) == [a1, a2]  # by name, any case
    assert ITEM.findall(_quick(admin_client, "оля шев")) == [a2]  # every word must match
    html = _quick(admin_client, "Шевченко")
    assert "Шевченко" in html and "Північ" in html and "quick-item-active" in html
    # Too short or nothing found: a hint, no links.
    assert ITEM.findall(_quick(admin_client, "ш")) == []
    assert "data-quick-none" not in _quick(admin_client, "ш")
    none = _quick(admin_client, "нематакого")
    assert ITEM.findall(none) == [] and "data-quick-none" in none
    # A fragment, not a whole page.
    assert "<html" not in html and "<nav" not in html


def test_more_matches_than_shown_link_to_the_full_list(admin_client: TestClient) -> None:
    north = club(admin_client, "Північ")
    for i in range(10):
        athlete(admin_client, f"Петренко{i:02d}", north)
    html = _quick(admin_client, "петренко")
    assert len(ITEM.findall(html)) == 8
    assert "data-quick-all" in html and 'href="/athletes?q=%D0%BF' in html


def test_coach_finds_only_athletes_of_own_clubs(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    mine = club(admin_client, "Мій клуб", [seed.coach.id])
    other = club(admin_client, "Чужий клуб")
    a1 = athlete(admin_client, "Сидоренко", mine, first="Свій")
    athlete(admin_client, "Сидорчук", other, first="Чужий")
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    assert ITEM.findall(_quick(coach_client, "сидор")) == [a1]
    assert len(ITEM.findall(_quick(admin_client, "сидор"))) == 2


def test_hidden_section_or_disabled_module_removes_the_box(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    assert "data-quick-search-open" in coach_client.get("/").text
    # Hidden for coaches in the interface settings: the box goes with the menu entry.
    r = admin_client.put(
        "/api/v1/admin/interface",
        json={"element": "nav:/athletes", "user_id": "*", "visible": False},
    )
    assert r.status_code in (200, 204), r.text
    assert "data-quick-search-open" not in coach_client.get("/").text
    assert coach_client.get("/athletes/quick", params={"q": "аб"}).status_code == 404
    assert "data-quick-search-open" in admin_client.get("/").text  # admins see everything


def test_disabled_module_removes_the_box(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    disable_module(admin_client, "athletes", "coach")
    assert "data-quick-search-open" not in coach_client.get("/").text
    assert coach_client.get("/athletes/quick", params={"q": "аб"}).status_code == 404
    assert "data-quick-search-open" in admin_client.get("/").text
    disable_module(admin_client, "athletes")
    html = admin_client.get("/").text
    assert "data-quick-search-open" not in html and 'id="quick-search"' not in html
    assert admin_client.get("/athletes/quick", params={"q": "аб"}).status_code == 404
