"""The code for the entrance in the top bar of the personal cabinet: whose it is, on which
pages, and how the phone that shows it learns that it has been read."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.models import AuditLog
from app.modules.attendance import qr
from app.modules.attendance.models import AttendanceCode
from tests.api.conftest_b import club, disable_module
from tests.api.test_attendance_qr import Hall, _at, _code, _device, _scan
from tests.api.test_portal import _athlete as portal_athlete
from tests.api.test_portal import _born, _invite, _join

SCANS = "/my/entry-code/scans"
CODES = re.compile(r'data-attendance-code="(\d+)"')


@pytest.fixture(autouse=True)
def _fresh_limiter() -> None:
    qr.limiter.reset()


class Door(Hall):
    """``Hall`` whose athlete has a cabinet of their own."""

    def __init__(self, app: FastAPI, admin: TestClient) -> None:
        super().__init__(admin)
        r = admin.post(
            f"/api/v1/athletes/{self.athlete}/account/invitations", json={"relation": "self"}
        )
        assert r.status_code == 201, r.text
        self.cabinet = _join(app, r.json()["url"], "bilia_dverei")

    def told(self) -> list[dict[str, Any]]:
        r = self.cabinet.get(SCANS)
        assert r.status_code == 200, r.text
        assert r.headers["cache-control"] == "no-store"
        return list(r.json()["scans"])


def _second_child(admin: TestClient, first: str, second: str) -> None:
    """The account of the first child gets the other child too."""
    links = admin.get(f"/api/v1/athletes/{first}/account").json()["links"]
    r = admin.post(
        f"/api/v1/athletes/{second}/account/links",
        json={"user_id": links[0]["user_id"], "relation": "parent"},
    )
    assert r.status_code == 201, r.text


def test_the_code_is_beside_the_mark_on_every_page(app: FastAPI, admin_client: TestClient) -> None:
    south = club(admin_client, "Оболонь")
    mine = portal_athlete(admin_client, "Власний", _born(20), south)
    cabinet = _join(app, _invite(admin_client, mine, "self")["url"], "zavzhdy_poruch")
    code = [_code(admin_client, mine)]
    for path in ("/my", "/my/messages", "/my/notifications", "/account/settings", "/help"):
        page = cabinet.get(path)
        assert page.status_code == 200, path
        assert CODES.findall(page.text) == code, path
        head = page.text[page.text.index("topbar-brand") : page.text.index('id="sidebar"')]
        assert 'aria-label="Відкрити QR-код для входу"' in head, path
    # The staff have no code of their own.
    assert "data-entry-code" not in admin_client.get("/account/settings").text


def test_a_parent_has_the_codes_of_all_the_children(app: FastAPI, admin_client: TestClient) -> None:
    south = club(admin_client, "Оболонь")
    one = portal_athlete(admin_client, "Перша", _born(10), south)
    two = portal_athlete(admin_client, "Друга", _born(12), south)
    stranger = portal_athlete(admin_client, "Сусід", _born(11), south)
    parent = _join(app, _invite(admin_client, one, "parent")["url"], "mama_dvokh")
    _second_child(admin_client, one, two)
    page = parent.get("/my").text  # makes both, not only the one it shows
    assert set(CODES.findall(page)) == {_code(admin_client, a) for a in (one, two)}
    assert _code(admin_client, stranger) not in page
    assert page.count("data-entry-code-tab=") == 2


def test_the_cabinet_hears_of_the_scan(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    door = Door(app, admin_client)
    assert door.told() == []
    _at(monkeypatch, "18:02")
    assert _scan(app, door.device, door.code)["result"] == "marked"
    (scan,) = door.told()
    assert 0 <= scan.pop("age") < 60
    assert scan == {
        "athlete": door.athlete,
        "result": "marked",
        "tone": "success",
        "message": "Відмічено",
        "training": "Дорослі вечір · 18:00",
        "notice": "",
    }
    _scan(app, door.device, door.code)
    (scan,) = door.told()
    assert scan["result"] == "already" and scan["message"].startswith("Уже відмічено о ")

    # An old scan is no news, and the change log has the scans of the device only.
    db.expire_all()
    row = db.scalars(select(AttendanceCode)).one()
    row.last_scan_at = utcnow() - timedelta(minutes=11)
    db.commit()
    assert door.told() == []
    logged = select(AuditLog).where(
        AuditLog.entity_type == "attendance_code", AuditLog.action == "update"
    )
    assert db.scalars(logged).all() == []


def test_a_refusal_is_told_too(
    app: FastAPI, admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    door = Door(app, admin_client)
    _at(monkeypatch, "12:00")
    assert _scan(app, door.device, door.code)["result"] == "no_training"
    (scan,) = door.told()
    assert scan["result"] == "no_training" and scan["tone"] == "warning"
    assert scan["message"] == "Зараз немає вашого тренування"


def test_a_moved_training_is_worded_again() -> None:
    """What is kept by the code gives the same outcome back."""
    from datetime import date

    outcome = qr.ScanOutcome(
        qr.MOVED, training="Вечірня", start="18:00", moved_to=(date(2026, 12, 24), "19:00")
    )
    row = AttendanceCode()
    kept = {
        "result": "moved",
        "training": "Вечірня",
        "start": "18:00",
        "marked_at": "",
        "notice": False,
        "moved_to": ["2026-12-24", "19:00"],
    }
    row.last_scan = kept
    assert qr.last_outcome(row) == outcome
    row.last_scan = {"result": "of a newer version"}
    assert qr.last_outcome(row) is None


def test_nobody_hears_of_another_athlete(
    app: FastAPI, admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    door = Door(app, admin_client)
    other = portal_athlete(admin_client, "Сусід", _born(21), door.club)
    neighbour = _join(app, _invite(admin_client, other, "self")["url"], "susid_dverei")
    _at(monkeypatch, "18:02")
    _scan(app, door.device, door.code)
    assert neighbour.get(SCANS).json() == {"scans": []}
    assert admin_client.get(SCANS).status_code == 404
    with TestClient(app) as anonymous:
        assert anonymous.get(SCANS, follow_redirects=False).status_code in (303, 401, 403)


def test_attendance_off_takes_the_button_away(app: FastAPI, admin_client: TestClient) -> None:
    door = Door(app, admin_client)
    assert "data-entry-code" in door.cabinet.get("/my").text
    disable_module(admin_client, "attendance")
    assert "data-entry-code" not in door.cabinet.get("/my").text
    assert door.told() == []


def test_a_new_code_replaces_the_shown_one(app: FastAPI, admin_client: TestClient) -> None:
    door = Door(app, admin_client)
    _device(admin_client, door.club, "Другий вхід")
    old = CODES.findall(door.cabinet.get("/my").text)
    r = admin_client.post(f"/api/v1/attendance/codes/{door.athlete}/renew")
    assert r.status_code == 200, r.text
    new = CODES.findall(door.cabinet.get("/my/messages").text)
    assert new == [r.json()["code"]] and new != old
