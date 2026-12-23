"""The administrator's trash: deleted records in one place, and their restore."""

from __future__ import annotations

import re
from decimal import Decimal

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import i18n
from app.core.db import utcnow
from app.core.modules.registry import registry
from app.core.trash import TRASH_EXTENSION_POINT
from app.modules.athletes.models import Athlete
from app.modules.membership.models import DiscountGroup, DiscountMember, DiscountRule
from app.modules.regalia.models import Title
from tests.api.test_athletes import ADULT
from tests.api.test_competitions import PAST, _tournament
from tests.api.test_i18n_coverage import _seed_demo
from tests.api.test_member_clubs import _club
from tests.api.test_teams import _add, _team
from tests.conftest import Seed, club_day, page_csrf

TRASH = "/api/v1/admin/trash"


def _athlete(client: TestClient, last: str = "Кошовий") -> str:
    r = client.post("/api/v1/athletes", json={**ADULT, "last_name": last})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _trash(client: TestClient, kind: str | None = None) -> dict:
    r = client.get(TRASH, params={"kind": kind} if kind else None)
    assert r.status_code == 200, r.text
    return dict(r.json())


def _restore(client: TestClient, kind: str, id_: str) -> int:
    return client.post(f"{TRASH}/{kind}/{id_}/restore").status_code


def test_deleted_record_is_listed_and_comes_back(admin_client: TestClient, seed: Seed) -> None:
    t = _tournament(admin_client, name="Кубок Дніпра")
    assert _trash(admin_client)["items"] == []
    assert admin_client.delete(f"/api/v1/tournaments/{t['id']}").status_code == 204

    data = _trash(admin_client)
    (item,) = data["items"]
    assert item["kind"] == "tournament" and item["id"] == t["id"]
    assert "Кубок Дніпра" in item["title"] and "Київ" in item["title"]
    assert item["deleted_by"] == seed.admin.display_name
    assert item["restorable"] is True
    counts = {k["key"]: k["count"] for k in data["kinds"]}
    assert counts["tournament"] == 1 and counts["athlete"] == 0

    assert _restore(admin_client, "tournament", t["id"]) == 204
    assert _trash(admin_client)["items"] == []
    assert admin_client.get(f"/api/v1/tournaments/{t['id']}").status_code == 200
    # The restore is in the audit log like any other change.
    log = admin_client.get("/api/v1/admin/audit", params={"action": "restore"}).json()
    assert any(row["entity_id"] == t["id"] for row in log)
    # A record that is not deleted (any more) is not there to restore.
    assert _restore(admin_client, "tournament", t["id"]) == 404
    assert _restore(admin_client, "no_such_kind", t["id"]) == 404
    assert admin_client.get(TRASH, params={"kind": "no_such_kind"}).status_code == 404


def test_record_of_a_deleted_athlete_waits_for_the_athlete(admin_client: TestClient) -> None:
    a = _athlete(admin_client)
    t = _tournament(admin_client, name="Lviv Cup", starts_on=PAST)
    r = admin_client.post(
        f"/api/v1/athletes/{a}/results", json={"tournament_id": t["id"], "place": 1}
    )
    assert r.status_code == 201, r.text
    result = r.json()["id"]
    assert admin_client.delete(f"/api/v1/athletes/{a}/results/{result}").status_code == 204
    assert admin_client.delete(f"/api/v1/athletes/{a}").status_code == 204

    items = {i["kind"]: i for i in _trash(admin_client)["items"]}
    assert set(items) == {"athlete", "competition_result"}
    assert "Кошовий" in items["competition_result"]["title"]
    assert "Lviv Cup" in items["competition_result"]["title"]
    assert items["competition_result"]["restorable"] is False
    assert items["athlete"]["restorable"] is True
    assert [i["kind"] for i in _trash(admin_client, "athlete")["items"]] == ["athlete"]

    r = admin_client.post(f"{TRASH}/competition_result/{result}/restore")
    assert r.status_code == 422
    assert r.json()["detail"]["errors"] == {"_": "trash.error.parent"}

    assert _restore(admin_client, "athlete", a) == 204
    assert admin_client.get(f"/api/v1/athletes/{a}").status_code == 200
    assert _restore(admin_client, "competition_result", result) == 204
    results = admin_client.get(f"/api/v1/athletes/{a}/results").json()
    assert [x["id"] for x in results] == [result]


def test_restore_refused_when_the_record_was_made_again(admin_client: TestClient) -> None:
    club = _club(admin_client, "Північ")
    a = admin_client.post(
        "/api/v1/athletes", json={**ADULT, "last_name": "Двічі", "member_club": club}
    ).json()["id"]
    team = _team(admin_client, club)
    first = _add(admin_client, team["id"], a)["roster"]["members"][0]["id"]
    assert admin_client.delete(f"/api/v1/teams/{team['id']}/members/{first}").status_code == 204
    _add(admin_client, team["id"], a)

    r = admin_client.post(f"{TRASH}/team_member/{first}/restore")
    assert r.status_code == 422
    assert r.json()["detail"]["errors"] == {"_": "trash.error.conflict"}
    # Nothing was changed and the trash still works.
    (item,) = _trash(admin_client, "team_member")["items"]
    assert item["id"] == first and "Двічі" in item["title"]


def test_registration_made_again_is_not_restored_twice(admin_client: TestClient) -> None:
    """The database has no unique index here: the module's own rule is repeated."""
    a = _athlete(admin_client)
    t = _tournament(admin_client)
    url = f"/api/v1/athletes/{a}/registrations"
    first = admin_client.post(url, json={"tournament_id": t["id"]}).json()["id"]
    assert admin_client.delete(f"{url}/{first}").status_code == 204
    assert admin_client.post(url, json={"tournament_id": t["id"]}).status_code == 201

    r = admin_client.post(f"{TRASH}/tournament_registration/{first}/restore")
    assert r.status_code == 422
    assert r.json()["detail"]["errors"] == {"_": "trash.error.conflict"}
    assert len(admin_client.get(url).json()) == 1


def test_training_marked_again_is_not_restored_twice(admin_client: TestClient) -> None:
    club = _club(admin_client, "Зал")
    a = admin_client.post(
        "/api/v1/athletes", json={**ADULT, "last_name": "Присутній", "member_club": club}
    ).json()["id"]
    body = {
        "member_club_id": club,
        "held_on": club_day().isoformat(),
        "marks": [{"athlete_id": a, "status": "present"}],
    }
    first = admin_client.post("/api/v1/attendance/sessions", json=body).json()["id"]
    assert admin_client.delete(f"/api/v1/attendance/sessions/{first}").status_code == 204
    again = admin_client.post("/api/v1/attendance/sessions", json=body)
    assert again.status_code == 201 and again.json()["id"] != first

    r = admin_client.post(f"{TRASH}/attendance_session/{first}/restore")
    assert r.status_code == 422
    assert r.json()["detail"]["errors"] == {"_": "attendance.error.restore_twin"}
    # The module's own restore keeps the same rule.
    r = admin_client.post(f"/api/v1/attendance/sessions/{first}/restore")
    assert r.status_code == 422 and r.json()["errors"] == {"_": "attendance.error.restore_twin"}

    # Without the second sheet the first one comes back, even while its club is deleted.
    second = again.json()["id"]
    assert admin_client.delete(f"/api/v1/attendance/sessions/{second}").status_code == 204
    admin_client.post(f"/admin/member-clubs/{club}/delete", follow_redirects=False)
    assert _restore(admin_client, "attendance_session", first) == 204


def test_restored_club_gives_the_coach_the_athletes_back(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    from tests.api.test_admin import set_level

    club = _club(admin_client, "Південь", [seed.coach.id])
    admin_client.post(
        "/api/v1/athletes", json={**ADULT, "last_name": "Південний", "member_club": club}
    )
    set_level(admin_client, seed, "athlete.core", "read")
    admin_client.post(f"/admin/member-clubs/{club}/delete", follow_redirects=False)
    assert coach_client.get("/api/v1/athletes").json()["items"] == []
    # The clubs page counts the athlete as one without a club.
    assert "/athletes?club=none" in admin_client.get("/admin/member-clubs").text
    # Editing the athlete meanwhile ("no club" is what the form posts) keeps the club.
    (a,) = admin_client.get("/api/v1/athletes", params={"club": "none"}).json()["items"]
    r = admin_client.patch(
        f"/api/v1/athletes/{a['id']}", json={"nickname": "Південь", "member_club": None}
    )
    assert r.status_code == 200, r.text

    assert _restore(admin_client, "member_club", club) == 204
    names = [a["last_name"] for a in coach_client.get("/api/v1/athletes").json()["items"]]
    assert names == ["Південний"]


def test_trash_is_for_administrators_only(
    admin_client: TestClient, coach_client: TestClient
) -> None:
    t = _tournament(admin_client)
    admin_client.delete(f"/api/v1/tournaments/{t['id']}")
    assert coach_client.get(TRASH).status_code == 403
    assert coach_client.get("/admin/trash").status_code == 403
    assert coach_client.post(f"{TRASH}/tournament/{t['id']}/restore").status_code == 403
    assert _trash(admin_client)["items"][0]["id"] == t["id"]


def test_switched_off_module_keeps_its_records_out(admin_client: TestClient) -> None:
    t = _tournament(admin_client)
    admin_client.delete(f"/api/v1/tournaments/{t['id']}")
    off = {"module": "competitions", "role": "*", "enabled": False}
    assert admin_client.put("/api/v1/admin/modules", json=off).status_code == 204

    data = _trash(admin_client)
    assert data["items"] == []
    assert "tournament" not in {k["key"] for k in data["kinds"]}
    assert _restore(admin_client, "tournament", t["id"]) == 404


def test_trash_page_and_restore_button(admin_client: TestClient) -> None:
    page = admin_client.get("/admin/trash")
    assert page.status_code == 200 and "data-trash-empty" in page.text

    a = _athlete(admin_client, "Сторінковий")
    today = club_day().isoformat()
    r = admin_client.post(
        "/api/v1/medical/certificates",
        data={"athlete_id": a, "issued_on": today, "valid_until": today},
    )
    assert r.status_code == 201, r.text
    cert = r.json()["id"]
    assert admin_client.delete(f"/api/v1/medical/certificates/{cert}").status_code == 204

    page = admin_client.get("/admin/trash")
    assert 'data-trash-item="medical_certificate"' in page.text
    assert "Сторінковий" in page.text and "Медична довідка" in page.text
    # The settings menu reaches the page: its section "data" opens on a page that lists it.
    data = re.search(
        r'href="([^"]+)"[^>]*data-admin-group="data"', admin_client.get("/admin/modules").text
    )
    assert data is not None
    assert 'href="/admin/trash"' in admin_client.get(data.group(1)).text

    token = page_csrf(admin_client, "/admin/trash")
    done = admin_client.post(
        f"/admin/trash/medical_certificate/{cert}/restore",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert done.status_code == 303 and done.headers["location"] == "/admin/trash"
    assert "data-trash-empty" in admin_client.get("/admin/trash").text


def test_every_kind_is_well_formed(app: FastAPI) -> None:
    kinds = [kind for _module, kind in registry.extensions(TRASH_EXTENSION_POINT)]
    assert len({k.key for k in kinds}) == len(kinds) > 15
    t = i18n.get_translator("uk")
    for kind in kinds:
        assert t.has(kind.label_key), kind.label_key
        assert hasattr(kind.model, "deleted_at") and hasattr(kind.model, "club_id"), kind.key
        for attr, parent in kind.parents:
            assert hasattr(kind.model, attr), (kind.key, attr)
            assert hasattr(parent, "deleted_at"), (kind.key, parent)


def add_kinds_missing_from_demo(db: Session, seed: Seed) -> None:
    """The demo data has no title, discount rule or group; every other kind is there."""
    club = seed.club.id
    someone = db.scalar(select(Athlete).where(Athlete.club_id == club).limit(1))
    assert someone is not None
    db.add(Title(club_id=club, athlete_id=someone.id, name="Майстер спорту"))
    db.add(DiscountRule(club_id=club, name="Друга дитина", value=Decimal("10")))
    joined = DiscountMember(club_id=club, athlete_id=someone.id)
    db.add(DiscountGroup(club_id=club, name="Друзі", member_rows=[joined]))
    db.commit()


def test_every_kind_names_its_records_and_restores_them(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """One record of every kind from the demo data goes to the trash: each gets a title
    a person can read, and everything comes back (parents first)."""
    _seed_demo(db, seed)
    add_kinds_missing_from_demo(db, seed)
    deleted: dict[str, str] = {}
    for _module, kind in registry.extensions(TRASH_EXTENSION_POINT):
        row = db.scalar(
            select(kind.model)
            .where(kind.model.club_id == seed.club.id, kind.model.deleted_at.is_(None))
            .limit(1)
        )
        if row is not None:
            row.deleted_at = utcnow()
            deleted[kind.key] = row.id
    db.commit()
    assert set(deleted) == {kind.key for _m, kind in registry.extensions(TRASH_EXTENSION_POINT)}

    items = _trash(admin_client)["items"]
    assert {i["kind"]: i["id"] for i in items} == deleted
    for item in items:
        assert item["title"] and item["title"] != item["id"], item
        assert item["deleted_by"] == seed.admin.display_name

    page = admin_client.get("/admin/trash")
    assert page.status_code == 200
    assert page.text.count("data-trash-item=") == len(deleted)

    for _round in range(4):
        left = _trash(admin_client)["items"]
        if not left:
            break
        assert any(i["restorable"] for i in left), left
        for item in left:
            if item["restorable"]:
                assert _restore(admin_client, item["kind"], item["id"]) == 204, item
    assert _trash(admin_client)["items"] == []
