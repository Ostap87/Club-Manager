"""Athletes module: minor emergency-contact rule, propose/approve flow, delete rules,
Cyrillic search."""

from __future__ import annotations

import re
from datetime import date

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import AuditLog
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


# ---- minor badge and the confirmed parent contact ----------------------------------------


def _verify_url(athlete_id: str) -> str:
    return f"/api/v1/athletes/{athlete_id}/emergency-contact/verify"


def test_minor_badge_on_profile_and_list(admin_client: TestClient) -> None:
    minor = admin_client.post("/api/v1/athletes", json={**MINOR, **EMERGENCY}).json()
    adult = admin_client.post("/api/v1/athletes", json=ADULT).json()
    page = admin_client.get(f"/athletes/{minor['id']}").text
    assert page.count("data-minor-badge") == 1
    assert "&lt;18" in page and "Неповнолітній, 12 років" in page
    assert "data-minor-badge" not in admin_client.get(f"/athletes/{adult['id']}").text
    for view in ("grid", "table"):
        listed = admin_client.get("/athletes", params={"view": view}).text
        assert listed.count("data-minor-badge") == 1, view


def test_admin_verifies_and_unverifies_the_emergency_contact(
    admin_client: TestClient, seed: Seed
) -> None:
    minor = admin_client.post("/api/v1/athletes", json={**MINOR, **EMERGENCY}).json()
    page = admin_client.get(f"/athletes/{minor['id']}").text
    assert "data-emergency-verify-btn" in page and "data-emergency-unverified" in page
    assert (
        admin_client.get(f"/api/v1/athletes/{minor['id']}").json()["emergency_verified_at"] is None
    )

    r = admin_client.post(_verify_url(minor["id"]))
    assert r.status_code == 200, r.text
    assert r.json()["emergency_verified_at"] and r.json()["emergency_verified_by"] == seed.admin.id
    page = admin_client.get(f"/athletes/{minor['id']}").text
    assert "data-emergency-verified" in page and "data-emergency-unverify" in page
    assert "data-emergency-verify-btn" not in page and "data-emergency-unverified" not in page
    assert re.search(r"Підтверджено \d\d\.\d\d\.\d{4}, " + seed.admin.display_name, page)

    r = admin_client.delete(_verify_url(minor["id"]))
    assert r.status_code == 200 and r.json()["emergency_verified_at"] is None
    assert r.json()["emergency_verified_by"] is None


def test_verify_web_form_htmx_and_redirect(admin_client: TestClient) -> None:
    minor = admin_client.post("/api/v1/athletes", json={**MINOR, **EMERGENCY}).json()
    base = f"/athletes/{minor['id']}/emergency-contact"
    r = admin_client.post(f"{base}/verify", headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert 'data-emergency-verify="verified"' in r.text and "<html" not in r.text
    r = admin_client.post(f"{base}/unverify", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("#emergency")
    assert (
        admin_client.get(f"/api/v1/athletes/{minor['id']}").json()["emergency_verified_at"] is None
    )


def test_adult_without_phone_cannot_be_verified(admin_client: TestClient) -> None:
    adult = admin_client.post("/api/v1/athletes", json=ADULT).json()
    assert admin_client.post(_verify_url(adult["id"])).status_code == 422
    page = admin_client.get(f"/athletes/{adult['id']}").text
    assert "data-emergency-verify-btn" not in page and "data-emergency-unverified" not in page
    r = admin_client.post(
        f"/athletes/{adult['id']}/emergency-contact/verify", headers={"HX-Request": "true"}
    )
    assert r.status_code == 204 and r.headers["HX-Redirect"].endswith("#emergency")


def test_only_a_direct_contact_writer_may_verify(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    club = _club(admin_client, "Home", [seed.coach.id])
    minor = admin_client.post(
        "/api/v1/athletes", json={**MINOR, **EMERGENCY, "member_club": club}
    ).json()
    set_level(admin_client, seed, "athlete.core", "read")
    for level in ("read", "propose"):
        set_level(admin_client, seed, "athlete.contacts", level)
        assert coach_client.post(_verify_url(minor["id"])).status_code == 403, level
        assert (
            coach_client.post(
                f"/athletes/{minor['id']}/emergency-contact/verify", follow_redirects=False
            ).status_code
            == 403
        ), level
        page = coach_client.get(f"/athletes/{minor['id']}").text
        assert "data-emergency-verify-btn" not in page, level
        assert "data-emergency-unverified" in page, level

    set_level(admin_client, seed, "athlete.contacts", "write")
    assert "data-emergency-verify-btn" in coach_client.get(f"/athletes/{minor['id']}").text
    r = coach_client.post(_verify_url(minor["id"]))
    assert r.status_code == 200 and r.json()["emergency_verified_by"] == seed.coach.id
    # Unverifying needs the same level.
    set_level(admin_client, seed, "athlete.contacts", "propose")
    assert coach_client.delete(_verify_url(minor["id"])).status_code == 403
    page = coach_client.get(f"/athletes/{minor['id']}").text
    assert "data-emergency-verified" in page and "data-emergency-unverify" not in page


def test_contact_change_resets_verification(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    club = _club(admin_client, "Home", [seed.coach.id])
    minor = admin_client.post(
        "/api/v1/athletes", json={**MINOR, **EMERGENCY, "member_club": club}
    ).json()
    url = f"/api/v1/athletes/{minor['id']}"

    def verified() -> bool:
        return admin_client.get(url).json()["emergency_verified_at"] is not None

    admin_client.post(_verify_url(minor["id"]))
    # Unrelated fields and the same phone again keep the mark.
    admin_client.patch(url, json={"nickname": "Кобзар", "emergency_relationship": "мати"})
    admin_client.patch(url, json={"emergency_phone": EMERGENCY["emergency_phone"]})
    assert verified()
    # A direct edit of the phone clears it.
    assert admin_client.patch(url, json={"emergency_phone": "067 765 43 21"}).status_code == 200
    assert not verified()

    # An approved proposal of the name clears it too.
    admin_client.post(_verify_url(minor["id"]))
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "athlete.contacts", "propose")
    r = coach_client.patch(url, json={"emergency_name": "Ірина Коваль"})
    assert r.status_code == 202, r.text
    assert verified()  # nothing changed yet
    r = admin_client.post(f"/api/v1/changes/{r.json()['change_id']}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    assert not verified()

    # Both steps are in the audit log, with no phone numbers in the new entries.
    rows = db.scalars(
        select(AuditLog).where(AuditLog.entity_type == "athlete", AuditLog.entity_id == minor["id"])
    ).all()
    marks = [r for r in rows if r.changes and "emergency_verified_at" in r.changes]
    assert len(marks) >= 3
    assert all("emergency_phone" not in r.changes for r in marks if len(r.changes) == 2)
