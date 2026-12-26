"""Whose training a recorded sheet is, and what a sheet opened again keeps: a sheet started
by a scan gets its coach when the one who leads the training marks it. The people and
clubs are invented."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import Role, User
from app.modules.attendance import qr
from app.modules.attendance.models import AttendanceSession
from tests.api.conftest_b import athlete, club, set_level
from tests.api.test_attendance_qr import Hall, _at, _scan
from tests.api.test_attendance_scanner import _assign
from tests.api.test_filters_trainings import JOURNAL, _get, _offers, _sessions
from tests.api.test_session_changes import _change, _slot_id
from tests.conftest import ADMIN_PASSWORD, Seed, add_user, club_day, web_login

TODAY = club_day()
API = "/api/v1/attendance"


@pytest.fixture(autouse=True)
def _fresh_limiter() -> None:
    qr.limiter.reset()


@pytest.fixture
def hall(
    app: FastAPI, admin_client: TestClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> Hall:
    """The coach's group; its athlete has scanned the code at the entrance."""
    made = Hall(admin_client)
    for resource, level in (
        ("athlete.core", "read"),
        ("training.group", "read"),
        ("attendance", "write"),
    ):
        assert set_level(admin_client, seed, resource, level) == 204
    _assign(admin_client, made.club, "Оболонь", seed.coach.id)
    group = f"/api/v1/groups/{made.group['id']}"
    r = admin_client.patch(group, json={"coach_user_id": seed.coach.id})
    assert r.status_code == 200, r.text
    _at(monkeypatch, "18:02")
    assert _scan(app, made.device, made.code)["result"] == "marked"
    return made


def _sheet(db: Session) -> AttendanceSession:
    db.expire_all()
    return db.scalars(select(AttendanceSession)).one()


def _mark(client: TestClient, sheet: str, athlete_id: str, status: str, code: int = 200) -> Any:
    body = {"marks": [{"athlete_id": athlete_id, "status": status}]}
    r = client.patch(f"{API}/sessions/{sheet}", json=body)
    assert r.status_code == code, r.text
    return r.json()


def test_the_coach_who_marks_a_scanned_sheet_is_named(
    hall: Hall, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    sheet = _sheet(db)
    assert sheet.coach_user_id is None
    # Somebody else corrects a mark: still nobody's.
    _mark(admin_client, sheet.id, hall.athlete, "absent")
    assert _sheet(db).coach_user_id is None
    # The same mark again changes nothing.
    _mark(coach_client, sheet.id, hall.athlete, "absent")
    assert _sheet(db).coach_user_id is None
    assert not _offers(_get(admin_client, JOURNAL), "coach")  # no sheet names anybody
    _mark(coach_client, sheet.id, hall.athlete, "present")
    assert _sheet(db).coach_user_id == seed.coach.id
    assert _sessions(_get(admin_client, JOURNAL, coach=seed.coach.id)) == [sheet.id]
    # Nobody takes a sheet that has a coach.
    _mark(admin_client, sheet.id, hall.athlete, "excused")
    assert _sheet(db).coach_user_id == seed.coach.id


def test_a_mark_taken_back_by_the_coach_counts_too(
    hall: Hall, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    body = {
        "source": f"group:{hall.group['id']}",
        "time": "18:00",
        "day": TODAY.isoformat(),
        "athlete_id": hall.athlete,
        "status": None,
    }
    r = coach_client.post(f"{API}/marks", json=body)
    assert r.status_code == 200, r.text
    sheet = _sheet(db)
    assert sheet.marks == [] and sheet.coach_user_id == seed.coach.id


def test_the_substitute_is_named_and_not_the_coach(
    hall: Hall, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    group = hall.group["id"]
    slot = _slot_id(admin_client, group)
    _change(admin_client, group, slot, kind="substitute", substitute_user_id=seed.admin.id)
    sheet = _sheet(db)
    _mark(coach_client, sheet.id, hall.athlete, "absent")
    assert _sheet(db).coach_user_id is None
    _mark(admin_client, sheet.id, hall.athlete, "present")
    assert _sheet(db).coach_user_id == seed.admin.id


def test_an_approved_proposal_is_of_its_author(
    hall: Hall, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    sheet = _sheet(db)
    sheet.held_on = TODAY - timedelta(days=7)
    db.commit()
    set_level(admin_client, seed, "attendance", "propose")
    sent = _mark(coach_client, sheet.id, hall.athlete, "absent", 202)
    r = admin_client.post(f"/api/v1/changes/{sent['change_id']}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    assert _sheet(db).coach_user_id == seed.coach.id


def test_opening_a_sheet_again_keeps_the_note(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    a, b = athlete(admin_client, "Перший", home), athlete(admin_client, "Другий", home)

    def held(client: TestClient, athlete_id: str, expect: int, **over: Any) -> Any:
        body = {
            "member_club_id": home,
            "held_on": (TODAY - timedelta(days=1)).isoformat(),
            "marks": [{"athlete_id": athlete_id, "status": "present"}],
            **over,
        }
        r = client.post(f"{API}/sessions", json=body)
        assert r.status_code == expect, r.text
        return r.json()

    # A proposal that starts the sheet, approved after somebody else has started it.
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "attendance", "propose")
    sent = held(coach_client, b, 202)
    held(admin_client, a, 201, note="Відкрите тренування")
    assert held(admin_client, a, 200)["note"] == "Відкрите тренування"
    r = admin_client.post(f"/api/v1/changes/{sent['change_id']}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    sheet = _sheet(db)
    assert sheet.note == "Відкрите тренування" and len(sheet.marks) == 2
    assert held(admin_client, a, 200, note=None)["note"] is None  # sent empty: taken off


def test_an_athlete_of_another_club_is_counted_and_not_named(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home, other = club(admin_client, "Дім", [seed.coach.id]), club(admin_client, "Сусіди")
    stays, moves = athlete(admin_client, "Лишився", home), athlete(admin_client, "Перейшов", home)
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "attendance", "read")
    body = {
        "member_club_id": home,
        "held_on": TODAY.isoformat(),
        "marks": [{"athlete_id": x, "status": "present"} for x in (stays, moves)],
    }
    sheet = admin_client.post(f"{API}/sessions", json=body).json()["id"]
    page = coach_client.get(f"/attendance/sessions/{sheet}").text
    assert "Перейшов" in page and "data-mark-unseen" not in page
    r = admin_client.patch(f"/api/v1/athletes/{moves}", json={"member_club": other})
    assert r.status_code == 200, r.text

    page = coach_client.get(f"/attendance/sessions/{sheet}").text
    assert "Лишився" in page and "Перейшов" not in page and moves not in page
    assert page.count("data-mark-unseen") == 1 and "Спортсмен іншого клубу" in page
    told = coach_client.get(f"{API}/sessions/{sheet}").json()
    assert told["present"] == 2
    assert {m["athlete_id"]: m["athlete_name"] for m in told["marks"]}[moves] == ""
    assert "Перейшов" in admin_client.get(f"/attendance/sessions/{sheet}").text
    assert "data-mark-unseen" not in admin_client.get(f"/attendance/sessions/{sheet}").text


def test_an_assistant_who_corrects_a_mark_is_not_the_coach(
    hall: Hall, app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    helper: User = add_user(db, seed.club, "pomichnyk", ADMIN_PASSWORD, Role.COACH)
    helper.email = "pomichnyk@example.test"  # who answers for a group can be reached
    db.commit()
    group = f"/api/v1/groups/{hall.group['id']}"
    _assign(admin_client, hall.club, "Оболонь", seed.coach.id, helper.id)
    r = admin_client.patch(group, json={"responsible_user_id": helper.id})
    assert r.status_code == 200, r.text
    for resource, level in (("athlete.core", "read"), ("attendance", "write")):
        r = admin_client.put(
            "/api/v1/admin/permissions",
            json={"user_id": helper.id, "resource": resource, "level": level},
        )
        assert r.status_code == 204, r.text
    with TestClient(app) as c:
        web_login(c, "pomichnyk", ADMIN_PASSWORD)
        _mark(c, _sheet(db).id, hall.athlete, "absent")
        assert _sheet(db).coach_user_id is None
        # A group without a coach: whoever answers for it leads it.
        assert admin_client.patch(group, json={"coach_user_id": None}).status_code == 200
        _mark(c, _sheet(db).id, hall.athlete, "present")
    assert _sheet(db).coach_user_id == helper.id
