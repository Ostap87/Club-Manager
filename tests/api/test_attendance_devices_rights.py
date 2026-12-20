"""The entrance devices page under the administrators' rights (owner's decision Q8-8 of
18.12.2026): ``admin.options`` at "read" shows the devices as text, without any form,
and every change is refused; "write" and the super-administrator see the page as
before; another club's devices stay out of sight."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import PermissionGrant
from app.modules.attendance.models import AttendanceDevice
from tests.api.conftest_b import club
from tests.api.test_admin_rights import _club_b, _signed_in, _staff
from tests.api.test_admin_rights_followups import _LAYOUT_POSTS, _give, _post_targets
from tests.conftest import ADMIN_PASSWORD, Seed, page_csrf

API = "/api/v1/attendance/devices"
DEVICES = "/admin/attendance-devices"


def _device(client: TestClient, member_club: str, name: str) -> dict[str, Any]:
    r = client.post(API, json={"name": name, "member_club_id": member_club})
    assert r.status_code == 201, r.text
    return dict(r.json())


def _deputy(app: FastAPI, admin: TestClient, db: Session, level: str) -> TestClient:
    """An administrator (not the super-administrator) with ``admin.options`` at ``level``."""
    deputy_id = _staff(admin, db, "deputy", "admin")
    _give(admin, deputy_id, "admin.options", level)
    return _signed_in(app, "deputy")


def test_read_shows_the_devices_without_any_form(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південний")
    device = _device(admin_client, south, "Рецепція тест")
    deputy = _deputy(app, admin_client, db, "read")

    page = deputy.get(DEVICES)
    assert page.status_code == 200, page.text
    assert "data-read-only" in page.text
    assert "Рецепція тест" in page.text and "Південний" in page.text
    assert "data-device-new" not in page.text
    assert _post_targets(page.text) <= _LAYOUT_POSTS

    token = page_csrf(deputy, "/attendance")
    did = device["id"]
    for path in (
        DEVICES,
        f"{DEVICES}/{did}/toggle",
        f"{DEVICES}/{did}/link",
        f"{DEVICES}/{did}/delete",
    ):
        r = deputy.post(
            path,
            data={"csrf_token": token, "name": "Інший", "member_club_id": south},
            follow_redirects=False,
        )
        assert r.status_code == 403, (path, r.status_code)
    # The API reads, and refuses every change.
    assert [d["id"] for d in deputy.get(API).json()] == [did]
    assert deputy.post(API, json={"name": "Інший", "member_club_id": south}).status_code == 403
    assert deputy.patch(f"{API}/{did}", json={"is_active": False}).status_code == 403
    assert deputy.post(f"{API}/{did}/link").status_code == 403
    assert deputy.delete(f"{API}/{did}").status_code == 403
    db.expire_all()
    row = db.get(AttendanceDevice, did)
    assert row is not None and row.is_active and row.deleted_at is None
    assert db.scalars(select(AttendanceDevice)).all() == [row]


def test_read_is_not_asked_to_create_the_first_device(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    deputy = _deputy(app, admin_client, db, "read")
    page = deputy.get(DEVICES)
    assert page.status_code == 200, page.text
    assert "Пристроїв ще немає." in page.text
    assert "Створіть перший" not in page.text
    assert "Створіть перший" in admin_client.get(DEVICES).text


def test_write_and_the_superadmin_see_the_page_as_before(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південний")
    did = _device(admin_client, south, "Рецепція тест")["id"]
    deputy = _deputy(app, admin_client, db, "write")
    expected = {
        DEVICES,
        f"{DEVICES}/{did}/toggle",
        f"{DEVICES}/{did}/link",
        f"{DEVICES}/{did}/delete",
    }
    for who in (admin_client, deputy):
        page = who.get(DEVICES)
        assert page.status_code == 200, page.text
        assert "data-read-only" not in page.text
        assert "data-device-new" in page.text
        assert expected <= _post_targets(page.text)
    token = page_csrf(deputy, DEVICES)
    r = deputy.post(f"{DEVICES}/{did}/toggle", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303
    assert deputy.patch(f"{API}/{did}", json={"is_active": True}).status_code == 200
    made = deputy.post(API, json={"name": "Друга", "member_club_id": south})
    assert made.status_code == 201, made.text


def test_another_clubs_devices_stay_invisible(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    other, admin_b = _club_b(db)
    db.add(
        PermissionGrant(
            club_id=other.id, user_id=admin_b.id, resource="admin.options", level="write"
        )
    )
    db.commit()
    b = _signed_in(app, "admin_b", ADMIN_PASSWORD)
    theirs = _device(b, club(b, "Північний"), "Чужий вхід")["id"]
    deputy_id = _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    for level in ("read", "write"):
        _give(admin_client, deputy_id, "admin.options", level)
        for who in (deputy, admin_client):
            assert theirs not in {d["id"] for d in who.get(API).json()}
            assert "Чужий вхід" not in who.get(DEVICES).text
        assert deputy.patch(f"{API}/{theirs}", json={"is_active": False}).status_code in (
            403,
            404,
        )
    # With "write" the answer is "not found", never a change of the other club's device.
    token = page_csrf(deputy, DEVICES)
    r = deputy.post(f"{DEVICES}/{theirs}/toggle", data={"csrf_token": token})
    assert r.status_code == 404
    assert deputy.delete(f"{API}/{theirs}").status_code == 404
    db.expire_all()
    row = db.get(AttendanceDevice, theirs)
    assert row is not None and row.is_active and row.deleted_at is None
