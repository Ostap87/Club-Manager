"""Club-to-club sharing: strict coach scope plus explicit, field-limited read-only shares."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import AccessTally, AuditLog
from app.core.rbac.permissions import Role
from tests.api.test_admin import set_level
from tests.api.test_member_clubs import _athlete, _club, _names
from tests.conftest import Seed, add_user, club_day, web_login

PASSWORD = "coach-two-password-123"


@pytest.fixture
def coach2(db: Session, seed: Seed) -> str:
    return add_user(db, seed.club, "coach2", PASSWORD, Role.COACH).id


@pytest.fixture
def coach2_client(app: FastAPI, coach2: str) -> Iterator[TestClient]:
    with TestClient(app) as c:
        web_login(c, "coach2", PASSWORD)
        yield c


def _level(admin: TestClient, user_id: str, resource: str, level: str) -> None:
    r = admin.put(
        "/api/v1/admin/permissions", json={"user_id": user_id, "resource": resource, "level": level}
    )
    assert r.status_code == 204, r.text


@pytest.fixture
def world(admin_client: TestClient, seed: Seed, coach2: str) -> dict[str, str]:
    north = _club(admin_client, "Північ", [seed.coach.id])
    south = _club(admin_client, "Південь", [coach2])
    w = {
        "north": north,
        "south": south,
        "east": _club(admin_client, "Схід"),
        "a1": _athlete(admin_client, "Перший", north),
        "a2": _athlete(admin_client, "Другий", north),
        "b1": _athlete(admin_client, "Південний", south),
    }
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "athlete.share", "write")
    _level(admin_client, coach2, "athlete.core", "read")
    _level(admin_client, coach2, "athlete.share", "read")
    return w


def _share(client: TestClient, **over: object) -> tuple[int, str]:
    data: dict[str, object] = {
        "title": "Чемпіонат",
        "from_club": "",
        "targets": [],
        "athletes": [],
        "fields": ["full_name", "birth_date"],
    } | over
    r = client.post("/sharing", data=data, follow_redirects=False)
    return r.status_code, r.headers.get("location", "").rsplit("/", 1)[-1]


def test_coach_sees_only_own_club(
    world: dict[str, str], coach_client: TestClient, coach2_client: TestClient
) -> None:
    assert _names(coach_client) == {"Перший", "Другий"}
    assert _names(coach2_client) == {"Південний"}


def test_share_exposes_only_chosen_athletes_and_fields(
    world: dict[str, str], coach_client: TestClient, coach2_client: TestClient
) -> None:
    status, sid = _share(
        coach_client, from_club=world["north"], targets=[world["south"]], athletes=[world["a1"]]
    )
    assert status == 303

    incoming = coach2_client.get("/api/v1/athlete-shares").json()["incoming"]
    assert [s["id"] for s in incoming] == [sid]
    body = coach2_client.get(f"/api/v1/athlete-shares/{sid}/rows").json()
    assert [c["key"] for c in body["columns"]] == ["full_name", "birth_date"]
    assert len(body["rows"]) == 1
    assert body["rows"][0]["full_name"].startswith("Перший")
    assert set(body["rows"][0]) == {"full_name", "birth_date"}
    # Shared athletes never appear in the recipient's own roster or profile pages.
    assert _names(coach2_client) == {"Південний"}
    assert coach2_client.get(f"/api/v1/athletes/{world['a1']}").status_code == 404
    assert coach2_client.get(f"/sharing/{sid}").status_code == 200

    # Recipient can't manage it; nobody but the admin can delete it.
    assert coach2_client.get(f"/sharing/{sid}/edit").status_code == 403
    assert coach2_client.post(f"/sharing/{sid}/toggle").status_code == 403
    assert coach_client.post(f"/sharing/{sid}/delete").status_code == 403


def test_whole_club_share_follows_membership(
    world: dict[str, str],
    admin_client: TestClient,
    coach_client: TestClient,
    coach2_client: TestClient,
) -> None:
    _, sid = _share(
        coach_client, from_club=world["north"], targets=[world["south"]], all_athletes="true"
    )
    rows = coach2_client.get(f"/api/v1/athlete-shares/{sid}/rows").json()["rows"]
    assert len(rows) == 2
    r = admin_client.patch(f"/api/v1/athletes/{world['a2']}", json={"member_club": world["east"]})
    assert r.status_code == 200, r.text
    rows = coach2_client.get(f"/api/v1/athlete-shares/{sid}/rows").json()["rows"]
    assert len(rows) == 1


def test_deleted_club_shares_nothing(
    world: dict[str, str],
    admin_client: TestClient,
    coach_client: TestClient,
    coach2_client: TestClient,
) -> None:
    """The athletes of a deleted club are "without a club": nobody reads them through a
    share the club once gave."""
    _, sid = _share(
        coach_client, from_club=world["north"], targets=[world["south"]], all_athletes="true"
    )
    assert len(coach2_client.get(f"/api/v1/athlete-shares/{sid}/rows").json()["rows"]) == 2

    r = admin_client.post(f"/admin/member-clubs/{world['north']}/delete", follow_redirects=False)
    assert r.status_code == 303
    assert coach2_client.get("/api/v1/athlete-shares").json()["incoming"] == []
    assert coach2_client.get(f"/api/v1/athlete-shares/{sid}/rows").status_code in (403, 404)

    # Back with the club.
    assert (
        admin_client.post(f"/api/v1/admin/trash/member_club/{world['north']}/restore").status_code
        == 204
    )
    assert len(coach2_client.get(f"/api/v1/athlete-shares/{sid}/rows").json()["rows"]) == 2


def test_sharer_limits(world: dict[str, str], coach_client: TestClient) -> None:
    # Foreign club, foreign athlete, unreadable field, own club as target, nothing chosen.
    assert (
        _share(
            coach_client, from_club=world["south"], targets=[world["east"]], all_athletes="true"
        )[0]
        == 422
    )
    assert (
        _share(
            coach_client, from_club=world["north"], targets=[world["south"]], athletes=[world["b1"]]
        )[0]
        == 422
    )
    assert (
        _share(
            coach_client,
            from_club=world["north"],
            targets=[world["south"]],
            all_athletes="true",
            fields=["phone"],
        )[0]
        == 422
    )
    assert (
        _share(
            coach_client, from_club=world["north"], targets=[world["north"]], all_athletes="true"
        )[0]
        == 422
    )
    assert _share(coach_client, from_club=world["north"], targets=[world["south"]])[0] == 422


def test_empty_source_club_is_required_not_out_of_scope(
    world: dict[str, str], coach_client: TestClient
) -> None:
    r = coach_client.post(
        "/sharing",
        data={
            "title": "Збори",
            "targets": [world["south"]],
            "all_athletes": "true",
            "fields": ["full_name"],
        },
        follow_redirects=False,
    )
    assert r.status_code == 422
    error = re.search(r'id="from_club-error">([^<]*)<', r.text)
    assert error and "Обов" in error.group(1)
    assert "лише свої клуби" not in r.text


def test_paused_expired_and_unrelated_clubs_see_nothing(
    world: dict[str, str],
    admin_client: TestClient,
    coach_client: TestClient,
    coach2_client: TestClient,
) -> None:
    yesterday = (club_day() - timedelta(days=1)).isoformat()
    _, old = _share(
        coach_client,
        from_club=world["north"],
        targets=[world["south"]],
        all_athletes="true",
        expires_on=yesterday,
    )
    _, east = _share(
        coach_client, from_club=world["north"], targets=[world["east"]], all_athletes="true"
    )
    _, live = _share(
        coach_client, from_club=world["north"], targets=[world["south"]], all_athletes="true"
    )
    assert [s["id"] for s in coach2_client.get("/api/v1/athlete-shares").json()["incoming"]] == [
        live
    ]
    assert coach2_client.get(f"/api/v1/athlete-shares/{old}/rows").status_code == 403
    assert coach2_client.get(f"/api/v1/athlete-shares/{east}/rows").status_code == 403

    assert coach_client.post(f"/sharing/{live}/toggle", follow_redirects=False).status_code == 303
    assert coach2_client.get("/api/v1/athlete-shares").json()["incoming"] == []
    assert coach2_client.get(f"/api/v1/athlete-shares/{live}/rows").status_code == 403

    assert admin_client.post(f"/sharing/{live}/delete", follow_redirects=False).status_code == 303
    assert len(coach_client.get("/api/v1/athlete-shares").json()["outgoing"]) == 2


def test_recipient_needs_permission_and_csv_is_audited(
    world: dict[str, str],
    admin_client: TestClient,
    coach_client: TestClient,
    coach2_client: TestClient,
    coach2: str,
    db: Session,
) -> None:
    _, sid = _share(
        coach_client, from_club=world["north"], targets=[world["south"]], all_athletes="true"
    )
    # The file needs the right to export athletes; the page itself does not.
    button = f'href="/sharing/{sid}/csv"'
    page = coach2_client.get(f"/sharing/{sid}")
    assert page.status_code == 200 and "Перший" in page.text and button not in page.text
    assert coach2_client.get(f"/sharing/{sid}/csv").status_code == 403
    assert not db.scalar(select(AuditLog).where(AuditLog.action == "export"))
    assert button in admin_client.get(f"/sharing/{sid}").text
    _level(admin_client, coach2, "athlete.core", "write")
    assert button in coach2_client.get(f"/sharing/{sid}").text
    r = coach2_client.get(f"/sharing/{sid}/csv")
    assert r.status_code == 200
    assert "Перший" in r.content.decode("utf-8-sig")
    assert db.scalar(
        select(AuditLog).where(AuditLog.action == "export", AuditLog.entity_type == "athlete_share")
    )

    _level(admin_client, coach2, "athlete.share", "none")
    assert coach2_client.get("/sharing").status_code == 403
    assert coach2_client.get(f"/api/v1/athlete-shares/{sid}/rows").status_code == 403


def test_shared_contacts_read_through_the_api_are_counted(
    world: dict[str, str],
    admin_client: TestClient,
    coach_client: TestClient,
    coach2_client: TestClient,
    db: Session,
    seed: Seed,
) -> None:
    """``app.core.watch``: a table without contacts is not."""
    set_level(admin_client, seed, "athlete.contacts", "read")  # to share them
    for fields, counted in ((["full_name"], 0), (["full_name", "phone"], 2)):
        _, sid = _share(
            coach_client,
            from_club=world["north"],
            targets=[world["south"]],
            athletes=[world["a1"], world["a2"]],
            fields=fields,
        )
        rows = coach2_client.get(f"/api/v1/athlete-shares/{sid}/rows").json()["rows"]
        assert len(rows) == 2
        db.expire_all()
        assert sum(db.scalars(select(AccessTally.cards))) == counted


def test_the_source_club_reads_a_share_by_its_own_rights(
    world: dict[str, str],
    admin_client: TestClient,
    coach_client: TestClient,
    coach2_client: TestClient,
    seed: Seed,
) -> None:
    """The share is made by an administrator; the other club sees all of it."""
    _, sid = _share(
        admin_client,
        from_club=world["north"],
        targets=[world["south"]],
        all_athletes="true",
        fields=["full_name", "phone"],
    )

    def columns(client: TestClient) -> list[str]:
        r = client.get(f"/api/v1/athlete-shares/{sid}/rows")
        assert r.status_code == 200, r.text
        return [c["key"] for c in r.json()["columns"]]

    set_level(admin_client, seed, "athlete.contacts", "none")
    assert columns(coach_client) == ["full_name"]
    assert columns(coach2_client) == columns(admin_client) == ["full_name", "phone"]
    set_level(admin_client, seed, "athlete.contacts", "read")
    assert columns(coach_client) == ["full_name", "phone"]
