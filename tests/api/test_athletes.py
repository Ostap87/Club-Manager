"""Athletes module: minor emergency-contact rule, propose/approve flow, delete rules,
Cyrillic search."""

from __future__ import annotations

import re
from datetime import date

from fastapi.testclient import TestClient
from sqlalchemy import select, text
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


# ---- minor badge and the parents' / guardians' contacts ---------------------------------

PARENT = {"name": "Петро Коваль", "relation": "father", "phone": "067 111 22 33"}


def _verify_url(athlete_id: str, parent_id: str) -> str:
    return f"/api/v1/athletes/{athlete_id}/parents/{parent_id}/verify"


def _first_parent(client: TestClient, athlete_id: str) -> dict:
    return client.get(f"/api/v1/athletes/{athlete_id}").json()["parents"][0]


def test_minor_badge_on_profile_and_list(admin_client: TestClient) -> None:
    minor = admin_client.post("/api/v1/athletes", json={**MINOR, **EMERGENCY}).json()
    adult = admin_client.post("/api/v1/athletes", json=ADULT).json()
    page = admin_client.get(f"/athletes/{minor['id']}").text
    assert page.count("data-minor-badge") == 1
    # One wording: the words for the eye, the whole phrase for a screen reader.
    assert "до 18" in page and "Неповнолітній, 12 років" in page and "&lt;18" not in page
    assert "data-minor-badge" not in admin_client.get(f"/athletes/{adult['id']}").text
    for view in ("grid", "table"):
        listed = admin_client.get("/athletes", params={"view": view}).text
        assert listed.count("data-minor-badge") == 1, view
        assert "&lt;18" not in listed and listed.count(">до 18<") == 1, view


def test_parents_api_round_trip(admin_client: TestClient) -> None:
    mother = {
        "name": "Олена Коваль",
        "relation": "mother",
        "phone": "067 123 45 67",
        "email": "Olena@Example.com",
        "telegram": "https://t.me/olena_koval",
    }
    r = admin_client.post(
        "/api/v1/athletes", json={**MINOR, **EMERGENCY, "parents": [mother, PARENT]}
    )
    assert r.status_code == 201, r.text
    parents = r.json()["parents"]
    assert [p["position"] for p in parents] == [0, 1]
    assert parents[0]["phone"].startswith("+380") and parents[0]["telegram"] == "olena_koval"
    assert parents[0]["email"] == "olena@example.com"
    assert parents[1]["relation"] == "father" and parents[1]["verified_at"] is None
    page = admin_client.get(f"/athletes/{r.json()['id']}").text
    assert page.count("data-parent=") == 2 and "t.me/olena_koval" in page

    # Removing one keeps the other (soft delete of the leftover row).
    url = f"/api/v1/athletes/{r.json()['id']}"
    r = admin_client.patch(url, json={"parents": [PARENT]})
    assert r.status_code == 200, r.text
    assert [p["name"] for p in r.json()["parents"]] == ["Петро Коваль"]


def test_parents_rules(admin_client: TestClient) -> None:
    three = [PARENT, {**PARENT, "phone": "067 111 22 34"}, {**PARENT, "phone": "067 111 22 35"}]
    r = admin_client.post("/api/v1/athletes", json={**ADULT, "parents": three})
    assert r.status_code == 422 and "parents" in r.text
    for bad in ({"relation": "uncle"}, {"telegram": "@ab"}, {"name": ""}):
        r = admin_client.post("/api/v1/athletes", json={**ADULT, "parents": [{**PARENT, **bad}]})
        assert r.status_code == 422, bad
    # The mark is not input.
    r = admin_client.post(
        "/api/v1/athletes",
        json={**ADULT, "parents": [{**PARENT, "verified_at": "2026-01-01T00:00:00Z"}]},
    )
    assert r.status_code == 422
    # Adults: the block is optional.
    r = admin_client.post("/api/v1/athletes", json=ADULT)
    assert r.status_code == 201 and r.json()["parents"] == []


def test_minor_gets_the_emergency_contact_as_first_parent(admin_client: TestClient) -> None:
    r = admin_client.post("/api/v1/athletes", json={**MINOR, **EMERGENCY})
    assert r.status_code == 201, r.text
    (parent,) = r.json()["parents"]
    assert parent["name"] == "Олена Коваль" and parent["relation"] == "mother"
    assert parent["phone"] == r.json()["emergency_phone"]
    # A parent with a phone of their own: the emergency contact is not copied.
    r = admin_client.post(
        "/api/v1/athletes",
        json={**MINOR, **EMERGENCY, "parents": [PARENT]},
        params={"confirm_duplicate": "true"},
    )
    assert [p["name"] for p in r.json()["parents"]] == ["Петро Коваль"]
    # Entries without a phone: the error points at the first entry's phone, even when
    # the emergency contact has one.
    no_phone = {**MINOR, **EMERGENCY, "parents": [{"name": "Петро"}]}
    r = admin_client.post("/api/v1/athletes", json=no_phone)
    assert r.status_code == 422
    assert r.json()["errors"] == {"parent_0_phone": "athletes.error.parent_phone_required"}


def _drop_parents(db: Session, athlete_id: str) -> None:
    db.execute(
        text("UPDATE athlete_parent SET deleted_at = CURRENT_TIMESTAMP WHERE athlete_id = :a"),
        {"a": athlete_id},
    )
    db.commit()


def test_emergency_parent_follows_the_contacts_permission(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    club = _club(admin_client, "Home", [seed.coach.id])
    minor = admin_client.post(
        "/api/v1/athletes", json={**MINOR, **EMERGENCY, "member_club": club}
    ).json()
    _drop_parents(db, minor["id"])  # e.g. a minor from before the block
    url = f"/api/v1/athletes/{minor['id']}"
    set_level(admin_client, seed, "athlete.core", "write")
    set_level(admin_client, seed, "athlete.contacts", "propose")

    # An edit of the core data creates no parent entry behind the contacts permission.
    r = coach_client.patch(url, json={"nickname": "Кобзар"})
    assert r.status_code == 200, r.text
    assert r.json()["nickname"] == "Кобзар" and r.json()["parents"] == []
    count = "SELECT count(*) FROM athlete_parent WHERE athlete_id = :a AND deleted_at IS NULL"
    assert db.execute(text(count), {"a": minor["id"]}).scalar() == 0

    # A change of the emergency contact proposes the derived entry with it.
    r = coach_client.patch(url, json={"emergency_phone": "067 999 88 77"})
    assert r.status_code == 202, r.text
    change = admin_client.get(f"/api/v1/changes/{r.json()['change_id']}").json()
    assert [p["phone"] for p in change["payload"]["parents"]] == ["+380679998877"]
    assert admin_client.get(url).json()["parents"] == []
    r = admin_client.post(f"/api/v1/changes/{r.json()['change_id']}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    assert [p["phone"] for p in admin_client.get(url).json()["parents"]] == ["+380679998877"]


def test_parents_null_keeps_and_empty_list_clears(admin_client: TestClient) -> None:
    adult = admin_client.post("/api/v1/athletes", json={**ADULT, "parents": [PARENT]}).json()
    url = f"/api/v1/athletes/{adult['id']}"
    r = admin_client.patch(url, json={"nickname": "Кобзар", "parents": None})
    assert r.status_code == 200 and [p["name"] for p in r.json()["parents"]] == ["Петро Коваль"]
    r = admin_client.patch(url, json={"parents": []})
    assert r.status_code == 200 and r.json()["parents"] == []


def test_parent_changes_touch_the_athlete(admin_client: TestClient, db: Session) -> None:
    adult = admin_client.post("/api/v1/athletes", json={**ADULT, "parents": [PARENT]}).json()
    stamp = "SELECT updated_at FROM athlete WHERE id = :a"

    def touched() -> object:
        db.rollback()
        return db.execute(text(stamp), {"a": adult["id"]}).scalar()

    db.execute(
        text("UPDATE athlete SET updated_at = '2000-01-01 00:00:00' WHERE id = :a"),
        {"a": adult["id"]},
    )
    db.commit()
    admin_client.post(_verify_url(adult["id"], adult["parents"][0]["id"]))
    assert not str(touched()).startswith("2000")
    db.execute(
        text("UPDATE athlete SET updated_at = '2000-01-01 00:00:00' WHERE id = :a"),
        {"a": adult["id"]},
    )
    db.commit()
    r = admin_client.patch(f"/api/v1/athletes/{adult['id']}", json={"parents": []})
    assert r.status_code == 200, r.text
    assert not str(touched()).startswith("2000")


def test_admin_verifies_and_unverifies_a_parent(admin_client: TestClient, seed: Seed) -> None:
    minor = admin_client.post("/api/v1/athletes", json={**MINOR, **EMERGENCY}).json()
    pid = minor["parents"][0]["id"]
    page = admin_client.get(f"/athletes/{minor['id']}").text
    assert "data-parent-verify-btn" in page and "data-parent-unverified" in page

    r = admin_client.post(_verify_url(minor["id"], pid))
    assert r.status_code == 200, r.text
    parent = r.json()["parents"][0]
    assert parent["verified_at"] and parent["verified_by"] == seed.admin.id
    page = admin_client.get(f"/athletes/{minor['id']}").text
    assert "data-parent-verified" in page and "data-parent-unverify" in page
    assert "data-parent-verify-btn" not in page and "data-parent-unverified" not in page
    assert re.search(r"Підтверджено \d\d\.\d\d\.\d{4}, " + seed.admin.display_name, page)

    r = admin_client.delete(_verify_url(minor["id"], pid))
    assert r.status_code == 200
    assert r.json()["parents"][0]["verified_at"] is None
    assert r.json()["parents"][0]["verified_by"] is None
    assert admin_client.post(_verify_url(minor["id"], "nope")).status_code == 404


def test_verify_web_form_htmx_and_redirect(admin_client: TestClient) -> None:
    minor = admin_client.post("/api/v1/athletes", json={**MINOR, **EMERGENCY}).json()
    base = f"/athletes/{minor['id']}/parents/{minor['parents'][0]['id']}"
    r = admin_client.post(f"{base}/verify", headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert 'data-parent-verify="verified"' in r.text and "<html" not in r.text
    r = admin_client.post(f"{base}/unverify", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("#parents")
    assert _first_parent(admin_client, minor["id"])["verified_at"] is None


def test_parent_without_phone_cannot_be_verified(admin_client: TestClient) -> None:
    adult = admin_client.post(
        "/api/v1/athletes", json={**ADULT, "parents": [{"name": "Петро"}]}
    ).json()
    pid = adult["parents"][0]["id"]
    assert admin_client.post(_verify_url(adult["id"], pid)).status_code == 422
    page = admin_client.get(f"/athletes/{adult['id']}").text
    assert "data-parent-verify-btn" not in page and "data-parent-unverified" not in page
    r = admin_client.post(
        f"/athletes/{adult['id']}/parents/{pid}/verify", headers={"HX-Request": "true"}
    )
    assert r.status_code == 204 and r.headers["HX-Redirect"].endswith("#parents")


def test_only_a_direct_contact_writer_may_verify(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    club = _club(admin_client, "Home", [seed.coach.id])
    minor = admin_client.post(
        "/api/v1/athletes", json={**MINOR, **EMERGENCY, "member_club": club}
    ).json()
    url = _verify_url(minor["id"], minor["parents"][0]["id"])
    web = f"/athletes/{minor['id']}/parents/{minor['parents'][0]['id']}/verify"
    set_level(admin_client, seed, "athlete.core", "read")
    for level in ("read", "propose"):
        set_level(admin_client, seed, "athlete.contacts", level)
        assert coach_client.post(url).status_code == 403, level
        assert coach_client.post(web, follow_redirects=False).status_code == 403, level
        page = coach_client.get(f"/athletes/{minor['id']}").text
        assert "data-parent-verify-btn" not in page, level
        assert "data-parent-unverified" in page, level

    set_level(admin_client, seed, "athlete.contacts", "write")
    assert "data-parent-verify-btn" in coach_client.get(f"/athletes/{minor['id']}").text
    r = coach_client.post(url)
    assert r.status_code == 200 and r.json()["parents"][0]["verified_by"] == seed.coach.id
    # Unverifying needs the same level.
    set_level(admin_client, seed, "athlete.contacts", "propose")
    assert coach_client.delete(url).status_code == 403
    page = coach_client.get(f"/athletes/{minor['id']}").text
    assert "data-parent-verified" in page and "data-parent-unverify" not in page


def test_parent_change_resets_verification(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    club = _club(admin_client, "Home", [seed.coach.id])
    minor = admin_client.post(
        "/api/v1/athletes", json={**MINOR, **EMERGENCY, "parents": [PARENT], "member_club": club}
    ).json()
    url = f"/api/v1/athletes/{minor['id']}"
    pid = minor["parents"][0]["id"]

    def verified() -> bool:
        return _first_parent(admin_client, minor["id"])["verified_at"] is not None

    admin_client.post(_verify_url(minor["id"], pid))
    # Unrelated fields, e-mail / Telegram and the same phone again keep the mark.
    admin_client.patch(url, json={"nickname": "Кобзар", "emergency_relationship": "мати"})
    admin_client.patch(url, json={"parents": [{**PARENT, "email": "petro@example.com"}]})
    assert verified()
    assert _first_parent(admin_client, minor["id"])["id"] == pid
    # A direct edit of the phone clears it.
    r = admin_client.patch(url, json={"parents": [{**PARENT, "phone": "067 765 43 21"}]})
    assert r.status_code == 200, r.text
    assert not verified()

    # An approved proposal of the name clears it too.
    admin_client.post(_verify_url(minor["id"], pid))
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "athlete.contacts", "propose")
    renamed = [{**PARENT, "name": "Ірина Коваль", "phone": "067 765 43 21"}]
    r = coach_client.patch(url, json={"parents": renamed})
    assert r.status_code == 202, r.text
    assert verified()  # nothing changed yet
    r = admin_client.post(f"/api/v1/changes/{r.json()['change_id']}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    assert not verified()

    # The marks and their resets are in the audit log of the parent entry.
    rows = db.scalars(
        select(AuditLog).where(AuditLog.entity_type == "athlete_parent", AuditLog.entity_id == pid)
    ).all()
    marks = [r for r in rows if r.changes and "verified_at" in r.changes]
    assert len(marks) >= 4


def test_reordered_parents_keep_their_marks_in_the_new_order(admin_client: TestClient) -> None:
    mother = {"name": "Олена", "relation": "mother", "phone": "067 123 45 00"}
    minor = admin_client.post(
        "/api/v1/athletes", json={**MINOR, **EMERGENCY, "parents": [PARENT, mother]}
    ).json()
    admin_client.post(_verify_url(minor["id"], minor["parents"][0]["id"]))
    r = admin_client.patch(f"/api/v1/athletes/{minor['id']}", json={"parents": [mother, PARENT]})
    assert r.status_code == 200, r.text
    got = [(p["name"], p["verified_at"] is not None) for p in r.json()["parents"]]
    assert got == [("Олена", False), ("Петро Коваль", True)]


def test_parent_marks_show_in_the_profile_history(admin_client: TestClient) -> None:
    minor = admin_client.post("/api/v1/athletes", json={**MINOR, **EMERGENCY}).json()
    admin_client.post(_verify_url(minor["id"], minor["parents"][0]["id"]))
    pid = minor["parents"][0]["id"]
    page = admin_client.get(f"/athletes/{minor['id']}").text
    entries = re.findall(r"<li class=\"relative\" data-history-parent>(.*?)</li>", page, re.S)
    assert entries and all("Батьки/опікуни №1" in e for e in entries)
    assert any("Підтверджено" in e for e in entries)
    for hidden in ("verified_at", "athlete_id", "club_id", "position"):
        assert not any(hidden in e for e in entries), hidden
    link = f"/admin/audit?entity_type=athlete_parent&entity_id={pid}"
    assert link in page
    audit = admin_client.get(
        "/admin/audit", params={"entity_type": "athlete_parent", "entity_id": pid}
    ).text
    assert "Батьки / опікуни" in audit


def test_profile_history_names_the_fields_in_words(admin_client: TestClient) -> None:
    """The «Історія» block says what changed as the change log does: «Прізвище», never
    ``last_name``, and no technical column of a new record."""
    who = admin_client.post(
        "/api/v1/athletes",
        json={"last_name": "Було", "first_name": "Тест", "birth_date": "1995-05-05"},
    ).json()["id"]
    r = admin_client.patch(f"/api/v1/athletes/{who}", json={"last_name": "Стало", "notes": "x"})
    assert r.status_code == 200, r.text
    page = admin_client.get(f"/athletes/{who}").text
    fields = re.findall(r'<p class="mt-0\.5 text-muted">(.*?)</p>', page, re.S)
    assert any("Прізвище" in f and "Нотатки" in f for f in fields), fields
    assert any("Ім&#39;я" in f or "Ім'я" in f for f in fields), fields
    for raw in ("last_name", "notes", "first_name", "deleted_at", "club_id", "id,"):
        assert not any(raw in f for f in fields), (raw, fields)


def test_parent_phone_badge_says_which_state(admin_client: TestClient, db: Session) -> None:
    minor = admin_client.post("/api/v1/athletes", json={**MINOR, **EMERGENCY}).json()
    page = admin_client.get(f"/athletes/{minor['id']}").text
    assert "Є телефон батьків" in page and "Потрібен телефон батьків" not in page
    _drop_parents(db, minor["id"])
    page = admin_client.get(f"/athletes/{minor['id']}").text
    assert "Потрібен телефон батьків" in page and "Є телефон батьків" not in page
