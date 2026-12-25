"""Helpers: private per-user lists, owner-controlled sharing, privacy (no IDOR), archive,
CSV export, athlete badge, audit redaction and the module gate."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import AuditLog, PermissionGrant, Role, User
from tests.api.conftest_b import menu_with_tabs
from tests.api.test_athletes import ADULT
from tests.conftest import COACH_PASSWORD, Seed, add_user, web_login

OTHER_PASSWORD = "Other-Pass-2026!"


def _grant(db: Session, seed: Seed, user: User, resource: str, level: str) -> None:
    db.add(PermissionGrant(club_id=seed.club.id, user_id=user.id, resource=resource, level=level))
    db.commit()


@pytest.fixture
def clients(app: FastAPI, db: Session, seed: Seed) -> Iterator[dict[str, TestClient]]:
    """admin (superadmin), coach and coach2 (helper=write), admin2 (plain admin)."""
    coach2 = add_user(db, seed.club, "coach2", OTHER_PASSWORD, Role.COACH)
    add_user(db, seed.club, "admin2", OTHER_PASSWORD, Role.ADMIN)
    for u in (seed.coach, coach2):
        _grant(db, seed, u, "helper", "write")
    out: dict[str, TestClient] = {}
    logins = {
        "admin": ("admin", "Admin-Pass-2026!"),
        "coach": ("coach", COACH_PASSWORD),
        "coach2": ("coach2", OTHER_PASSWORD),
        "admin2": ("admin2", OTHER_PASSWORD),
    }
    try:
        for key, (username, pw) in logins.items():
            c = TestClient(app)
            c.__enter__()
            web_login(c, username, pw)
            out[key] = c
        yield out
    finally:
        for c in out.values():
            c.__exit__(None, None, None)


def _user_id(c: TestClient) -> str:
    return str(c.get("/api/v1/auth/me").json()["id"])


def _helper(c: TestClient, **over: object) -> dict:
    body: dict[str, object] = {
        "first_name": "Олена",
        "last_name": "Коваль",
        "phone": "+380671234567",
        "telegram": "@olena_k",
        "email": "olena@gmail.com",
        "areas": ["transport", "media"],
        **over,
    }
    r = c.post("/api/v1/helpers", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _share(c: TestClient, grantee_id: str, level: str) -> dict:
    r = c.post("/api/v1/helpers/shares", json={"grantee_user_id": grantee_id, "level": level})
    assert r.status_code == 201, r.text
    return r.json()


def test_owner_crud_and_validation(clients: dict[str, TestClient]) -> None:
    c = clients["coach"]
    h = _helper(c)
    assert h["telegram"] == "olena_k" and h["can_edit"] is True and h["is_active"] is True
    assert h["areas"] == ["transport", "media"]
    assert [x["id"] for x in c.get("/api/v1/helpers").json()] == [h["id"]]

    r = c.patch(f"/api/v1/helpers/{h['id']}", json={"notes": "Має бус", "is_active": False})
    assert r.status_code == 200 and r.json()["notes"] == "Має бус"
    assert r.json()["is_active"] is False

    bad = c.post(
        "/api/v1/helpers",
        json={"first_name": " ", "telegram": "@abc", "email": "nope", "areas": ["x"]},
    )
    assert bad.status_code == 422
    assert {"first_name", "telegram", "email", "areas"} <= set(bad.json()["errors"])

    assert c.post(f"/api/v1/helpers/{h['id']}/archive").json()["archived"] is True
    assert c.get("/api/v1/helpers").json() == []
    assert [x["id"] for x in c.get("/api/v1/helpers?archived=true").json()] == [h["id"]]
    assert c.post(f"/api/v1/helpers/{h['id']}/restore").json()["archived"] is False

    assert c.get("/api/v1/helpers?q=КОВАЛЬ").json()[0]["id"] == h["id"]
    assert c.get("/api/v1/helpers?area=finance").json() == []


def test_lists_are_private_to_owner(clients: dict[str, TestClient]) -> None:
    h = _helper(clients["coach"])
    url = f"/api/v1/helpers/{h['id']}"
    for other in ("coach2", "admin", "admin2"):
        c = clients[other]
        assert c.get("/api/v1/helpers").json() == []
        assert c.get(url).status_code == 404
        assert c.patch(url, json={"first_name": "X"}).status_code == 404
        assert c.post(f"{url}/archive").status_code == 404
        assert c.get(f"/helpers/{h['id']}").status_code == 404
        assert c.get(f"/helpers/{h['id']}/edit").status_code == 404
        assert "Коваль" not in c.get("/helpers").text
        assert c.get("/api/v1/helpers/shared-with-me").json() == []
        # cannot write into somebody else's list either
        coach_id = _user_id(clients["coach"])
        r = c.post("/api/v1/helpers", json={"first_name": "Z", "owner_user_id": coach_id})
        assert r.status_code == 404


def test_read_and_write_shares_and_revoke(clients: dict[str, TestClient]) -> None:
    owner, reader, writer = clients["coach"], clients["coach2"], clients["admin2"]
    h = _helper(owner)
    url = f"/api/v1/helpers/{h['id']}"
    owner_id = _user_id(owner)
    s_read = _share(owner, _user_id(reader), "read")
    _share(owner, _user_id(writer), "write")

    got = reader.get(url).json()
    assert got["first_name"] == "Олена" and got["can_edit"] is False
    assert reader.patch(url, json={"first_name": "X"}).status_code == 403
    assert reader.post(f"{url}/archive").status_code == 403
    assert reader.get(f"/helpers/{h['id']}/edit").status_code == 403
    assert reader.get(f"/helpers/new?owner={owner_id}").status_code == 403
    incoming = reader.get("/api/v1/helpers/shared-with-me").json()
    assert [(i["owner_user_id"], i["level"]) for i in incoming] == [(owner_id, "read")]
    assert reader.get("/api/v1/helpers").json() == []  # own list stays separate
    assert "Коваль" in reader.get("/helpers").text
    # grantees cannot reshare: sharing only ever concerns the actor's own list
    assert [s["owner_user_id"] for s in reader.get("/api/v1/helpers/shares").json()] == []

    r = writer.patch(url, json={"phone": "+380501112233"})
    assert r.status_code == 200 and r.json()["can_edit"] is True
    added = writer.post("/api/v1/helpers", json={"first_name": "Петро", "owner_user_id": owner_id})
    assert added.status_code == 201 and added.json()["owner_user_id"] == owner_id
    assert {x["first_name"] for x in owner.get("/api/v1/helpers").json()} == {"Олена", "Петро"}

    assert owner.delete(f"/api/v1/helpers/shares/{s_read['id']}").status_code == 204
    assert reader.get(url).status_code == 404
    assert reader.get("/api/v1/helpers/shared-with-me").json() == []
    assert "Коваль" not in reader.get("/helpers").text
    # only the owner can revoke
    s_write = owner.get("/api/v1/helpers/shares").json()[0]
    assert writer.delete(f"/api/v1/helpers/shares/{s_write['id']}").status_code == 404

    # sharing again revives the share with the new level
    again = _share(owner, _user_id(reader), "write")
    assert again["id"] == s_read["id"] and again["level"] == "write"
    assert reader.get(url).json()["can_edit"] is True


def test_share_validation_and_access_page(clients: dict[str, TestClient]) -> None:
    owner = clients["coach"]
    me = _user_id(owner)
    assert (
        owner.post(
            "/api/v1/helpers/shares", json={"grantee_user_id": me, "level": "read"}
        ).status_code
        == 422
    )
    assert (
        owner.post(
            "/api/v1/helpers/shares", json={"grantee_user_id": "01NOPE", "level": "read"}
        ).status_code
        == 422
    )
    assert (
        owner.post(
            "/api/v1/helpers/shares",
            json={"grantee_user_id": _user_id(clients["coach2"]), "level": "x"},
        ).status_code
        == 422
    )
    page = owner.get("/helpers/access")
    assert page.status_code == 200 and "Coach2" in page.text and "Admin2" in page.text
    # On a phone the actions column hides; revoking stays reachable under the level.
    _share(owner, _user_id(clients["coach2"]), "read")
    page = owner.get("/helpers/access").text
    fold = page.split("data-phone-fold", 1)[1].split("</td>", 1)[0]
    assert "/revoke" in fold and page.count("/revoke") == 2


def test_module_gate_for_none_level(app: FastAPI, db: Session, seed: Seed) -> None:
    with TestClient(app) as c:
        web_login(c, "coach", COACH_PASSWORD)  # no helper grant -> level none
        assert 'href="/helpers"' not in menu_with_tabs(c)
        assert c.get("/helpers").status_code == 403
        assert c.get("/api/v1/helpers").status_code == 403
        assert c.post("/api/v1/helpers", json={"first_name": "A"}).status_code == 403


def test_web_flow_and_csv_export(clients: dict[str, TestClient], db: Session) -> None:
    c = clients["coach"]
    page = c.get("/helpers/new")
    assert page.status_code == 200
    token = c.headers["X-CSRF-Token"]
    r = c.post(
        "/helpers",
        data={
            "csrf_token": token,
            "first_name": "Іван",
            "last_name": "=cmd",
            "telegram": "ivan_helper",
            "areas": ["competitions", "orders"],
            "is_active": "1",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    detail = c.get(r.headers["location"])
    assert 'href="https://t.me/ivan_helper"' in detail.text
    bad = c.post("/helpers", data={"csrf_token": token, "first_name": "", "email": "x"})
    assert bad.status_code == 422

    csv = c.get("/helpers/export.csv")
    assert csv.status_code == 200 and csv.content.startswith(b"\xef\xbb\xbf")
    text = csv.content.decode("utf-8-sig")
    assert "\r\n" in text and ";" in text and "'=cmd" in text
    assert "Організація змагань" in text
    exported = db.scalar(select(AuditLog).where(AuditLog.action == "export"))
    assert exported is not None and exported.entity_type == "helper"


def test_audit_redacts_contacts(clients: dict[str, TestClient], db: Session) -> None:
    c = clients["coach"]
    h = _helper(c)
    c.patch(f"/api/v1/helpers/{h['id']}", json={"phone": "+380509998877", "first_name": "Оля"})
    rows = db.scalars(select(AuditLog).where(AuditLog.entity_id == h["id"])).all()
    assert {r.action for r in rows} >= {"create", "update"}
    blob = repr([(r.changes, r.summary) for r in rows])
    for secret in ("380671234567", "380509998877", "olena_k", "olena@gmail.com", "Коваль", "Оля"):
        assert secret not in blob


def test_athlete_badge_only_for_viewers_with_access(clients: dict[str, TestClient]) -> None:
    owner, other, coach = clients["admin"], clients["admin2"], clients["coach"]
    a = owner.post("/api/v1/athletes", json=ADULT)
    assert a.status_code == 201, a.text
    athlete_id = a.json()["id"]

    opts = owner.get(f"/helpers/athlete-options?q={ADULT['last_name'][:3]}").json()
    assert [o["id"] for o in opts] == [athlete_id]
    # a coach outside the athlete's member club can neither find nor link the athlete
    assert coach.get(f"/helpers/athlete-options?q={ADULT['last_name'][:3]}").json() == []
    r = coach.post("/api/v1/helpers", json={"first_name": "A", "athlete_id": athlete_id})
    assert r.status_code == 422 and r.json()["errors"]["athlete_id"] == "helpers.error.athlete"

    _helper(owner, athlete_id=athlete_id)
    marker = 'title="Ця людина є у вашому списку контактів'
    assert marker in owner.get(f"/athletes/{athlete_id}").text
    assert marker not in other.get(f"/athletes/{athlete_id}").text
    _share(owner, _user_id(other), "read")
    assert marker in other.get(f"/athletes/{athlete_id}").text


def test_outside_contacts_are_grouped_by_organization(
    clients: dict[str, TestClient], db: Session
) -> None:
    """People who have nothing to do with the club, but are the ones to call about a
    venue: organization, position and place; grouped and searchable; private in audit."""
    c = clients["coach"]
    people = [
        {
            "first_name": "Олег",
            "organization": "СК Олімп",
            "position": "ІТ-адміністратор",
            "place": "вул. Спортивна, 1",
            "areas": ["it", "venue"],
        },
        {
            "first_name": "Ірина",
            "organization": "СК Олімп",
            "position": "Начальник охорони",
            "areas": ["security"],
        },
        {"first_name": "Тарас", "areas": ["transport"]},
    ]
    for body in people:
        r = c.post("/api/v1/helpers", json=body)
        assert r.status_code == 201, r.text
    first = c.get("/api/v1/helpers").json()
    oleg = next(h for h in first if h["first_name"] == "Олег")
    assert (oleg["organization"], oleg["position"], oleg["place"]) == (
        "СК Олімп",
        "ІТ-адміністратор",
        "вул. Спортивна, 1",
    )
    assert oleg["areas"] == ["venue", "it"]
    page = c.get("/helpers").text
    assert page.count("data-org-group") == 2
    assert "Без організації" in page and "СК Олімп" in page and "Начальник охорони" in page
    assert page.index("Без організації") < page.index("СК Олімп")
    found = c.get("/helpers?q=охорон").text
    assert "Ірина" in found and "Олег" not in found and "Тарас" not in found
    assert "Олег" in c.get("/helpers?q=олімп&area=it").text
    assert "ІТ-адміністратор · СК Олімп" in c.get(f"/helpers/{oleg['id']}").text
    csv = c.get("/helpers/export.csv").content.decode("utf-8-sig")
    assert "Організація / заклад" in csv and "СК Олімп;ІТ-адміністратор;вул. Спортивна, 1" in csv
    # Nobody else sees them, and the audit keeps no values.
    assert clients["admin"].get(f"/api/v1/helpers/{oleg['id']}").status_code == 404
    logged = " ".join(
        str(x)
        for row in db.scalars(select(AuditLog).where(AuditLog.entity_type == "helper"))
        for x in (row.summary, row.changes)
    )
    assert "Олімп" not in logged and "охорони" not in logged


def test_list_empty_states(admin_client: TestClient) -> None:
    empty = admin_client.get("/helpers").text
    assert "data-empty-actions" in empty and "Застосувати" in empty
    filtered = admin_client.get("/helpers?q=zzz-nobody").text
    assert "data-empty-reset" in filtered and "Скинути фільтри" in filtered
    assert "data-empty-actions" not in filtered
    assert "Скинути</a>" not in filtered  # one reset, in the empty state, not two
