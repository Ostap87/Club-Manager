"""Athletes module: minor emergency-contact rule, propose/approve flow, delete rules,
Cyrillic search."""

from __future__ import annotations

from datetime import date

from fastapi.testclient import TestClient

from tests.api.test_admin import set_level
from tests.api.test_member_clubs import _club
from tests.conftest import Seed, club_day


def _birth(years: int) -> str:
    today = club_day()
    return date(today.year - years, 1, 1).isoformat()


ADULT = {"last_name": "Шевченко", "first_name": "Тарас", "birth_date": _birth(30)}
MINOR = {"last_name": "Коваль", "first_name": "Іванко", "birth_date": _birth(12)}
EMERGENCY = {
    "emergency_name": "Олена Коваль",
    "emergency_relationship": "мама",
    "emergency_phone": "067 123 45 67",
}


def test_minor_requires_emergency_contact(admin_client: TestClient) -> None:
    r = admin_client.post("/api/v1/athletes", json=MINOR)
    assert r.status_code == 422
    r = admin_client.post("/api/v1/athletes", json={**MINOR, **EMERGENCY})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["minor"] is True
    assert body["emergency_phone"].startswith("+380")
    # Removing the contact from a minor is rejected as well.
    r = admin_client.patch(f"/api/v1/athletes/{body['id']}", json={"emergency_phone": ""})
    assert r.status_code == 422


def test_adult_without_emergency_contact_is_fine(admin_client: TestClient) -> None:
    r = admin_client.post("/api/v1/athletes", json=ADULT)
    assert r.status_code == 201, r.text
    assert r.json()["minor"] is False


def test_coach_propose_then_admin_approves(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    club = _club(admin_client, "Home", [seed.coach.id])
    athlete = admin_client.post("/api/v1/athletes", json={**ADULT, "member_club": club}).json()
    set_level(admin_client, seed, "athlete.core", "propose")

    r = coach_client.patch(f"/api/v1/athletes/{athlete['id']}", json={"nickname": "Кобзар"})
    assert r.status_code == 202, r.text
    change_id = r.json()["change_id"]
    assert admin_client.get(f"/api/v1/athletes/{athlete['id']}").json().get("nickname") is None

    r = admin_client.post(f"/api/v1/changes/{change_id}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    assert admin_client.get(f"/api/v1/athletes/{athlete['id']}").json()["nickname"] == "Кобзар"


def test_coach_can_never_delete(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    athlete = admin_client.post("/api/v1/athletes", json=ADULT).json()
    set_level(admin_client, seed, "athlete.core", "write")
    assert coach_client.delete(f"/api/v1/athletes/{athlete['id']}").status_code == 403
    assert admin_client.delete(f"/api/v1/athletes/{athlete['id']}").status_code == 204
    r = admin_client.post(f"/api/v1/athletes/{athlete['id']}/restore")
    assert r.status_code == 200
    assert r.json()["deleted"] is False


def test_search_is_case_insensitive_for_cyrillic(admin_client: TestClient) -> None:
    admin_client.post("/api/v1/athletes", json=ADULT)
    for q in ("шевч", "ШЕВЧ", "Тарас"):
        r = admin_client.get("/api/v1/athletes", params={"q": q})
        assert r.status_code == 200
        assert r.json()["total"] == 1, q
