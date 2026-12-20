"""QR attendance: the athletes' personal codes, the entrance devices and what a scan does.

Every test sets the club's clock itself (``_at``): a scan is matched to the training that
is on now. The people and clubs are invented."""

from __future__ import annotations

import dataclasses
import logging
import re
import threading
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.routing import Route

from app.core import clock, options, timezones
from app.core.context import Actor
from app.core.db import get_db
from app.core.events.bus import bus
from app.core.models import AuditLog, Club, PermissionGrant, Role
from app.core.modules.registry import registry
from app.core.options import ClubOptions
from app.modules.athletes.models import Athlete, MemberClub
from app.modules.attendance import qr, qr_routes
from app.modules.attendance.events import AttendanceScanned
from app.modules.attendance.extensions import ROSTER_SOURCE, SCAN_NOTICE, ScanNotice
from app.modules.attendance.models import (
    AttendanceCode,
    AttendanceDevice,
    AttendanceMark,
    AttendanceSession,
)
from app.modules.attendance.qr_routes import MaskDeviceToken
from tests.api.conftest_b import athlete, club, disable_module, discipline, set_level
from tests.api.test_groups import _group, _members, _slot
from tests.api.test_membership_sessions import _membership, _numbers, _plan
from tests.api.test_portal import _athlete as portal_athlete
from tests.api.test_portal import _born, _invite, _join
from tests.conftest import ADMIN_PASSWORD, Seed, add_user, club_day, page_csrf, web_login

TODAY = club_day()
API = "/api/v1/attendance"
DEVICES = "/admin/attendance-devices"
PHONE = "+380501112233"  # what tests.api.test_portal gives its athletes


@pytest.fixture(autouse=True)
def _fresh_limiter() -> None:
    qr.limiter.reset()


def _at(monkeypatch: pytest.MonkeyPatch, hhmm: str, day_shift: int = 0) -> None:
    """Make it ``hhmm`` of the test's day on the club's clock."""
    hour, minute = (int(p) for p in hhmm.split(":"))
    local = datetime.combine(
        TODAY + timedelta(days=day_shift), time(hour, minute), timezones.installation_zone()
    )
    monkeypatch.setattr(clock, "_utcnow", lambda: local.astimezone(UTC))


def _device(client: TestClient, member_club: str, name: str = "Рецепція") -> dict[str, Any]:
    r = client.post(f"{API}/devices", json={"name": name, "member_club_id": member_club})
    assert r.status_code == 201, r.text
    return dict(r.json())


def _path(device: dict[str, Any]) -> str:
    return "/attendance/device/" + str(device["url"]).rsplit("/", 1)[-1]


def _code(client: TestClient, athlete_id: str) -> str:
    r = client.get(f"{API}/codes/{athlete_id}")
    assert r.status_code == 200, r.text
    return str(r.json()["code"])


def _scan(app: FastAPI, device: dict[str, Any], code: str, expect: int = 200) -> dict[str, Any]:
    """A scan as the device sends it: a browser that never signed in."""
    with TestClient(app) as kiosk:
        r = kiosk.post(_path(device) + "/scan", json={"code": code})
    assert r.status_code == expect, r.text
    return dict(r.json())


def _marks(db: Session, athlete_id: str) -> list[AttendanceMark]:
    db.expire_all()
    return list(db.scalars(select(AttendanceMark).where(AttendanceMark.athlete_id == athlete_id)))


def _scans(db: Session) -> list[AuditLog]:
    db.expire_all()
    return list(db.scalars(select(AuditLog).where(AuditLog.action == "scan").order_by(AuditLog.id)))


class Hall:
    """A member club with a group that trains today 18:00-19:30, one athlete in it, an
    entrance device and the athlete's code."""

    def __init__(self, admin: TestClient, last: str = "Коваленко", first: str = "Іван") -> None:
        self.club = club(admin, "Оболонь")
        self.discipline = discipline(admin)
        self.athlete = athlete(admin, last, self.club, first=first)
        self.group = _group(admin, self.club, "Дорослі вечір", discipline_id=self.discipline)
        _slot(admin, self.group["id"], start="18:00", end="19:30")
        _members(admin, self.group["id"], self.athlete)
        self.device = _device(admin, self.club)
        self.code = _code(admin, self.athlete)


# ---- a scan --------------------------------------------------------------------------------


def test_scan_marks_the_training_and_counts_it(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    hall = Hall(admin_client)
    membership = _membership(admin_client, hall.athlete, _plan(admin_client, sessions=8))
    assert _numbers(admin_client, membership["id"])[2] == 8
    events: list[AttendanceScanned] = []
    bus.subscribe(AttendanceScanned, events.append)

    _at(monkeypatch, "18:02")
    told = _scan(app, hall.device, hall.code)
    assert told["result"] == "marked" and told["tone"] == "success"
    assert told["name"] == "Іван К."
    assert told["training"] == "Дорослі вечір · 18:00"
    assert told["message"] == "Відмічено" and told["notice"] == ""

    marks = _marks(db, hall.athlete)
    assert [(m.status, m.source) for m in marks] == [("present", "qr")]
    session = db.get(AttendanceSession, marks[0].session_id)
    assert session is not None
    # The sheet the coach opens for this training, not a sheet of its own.
    assert (session.held_on, session.start_time, session.source) == (
        TODAY,
        time(18, 0),
        f"group:{hall.group['id']}",
    )
    assert session.member_club_id == hall.club and session.discipline_id == hall.discipline
    assert _numbers(admin_client, membership["id"])[2] == 7

    # The second scan of the same training writes nothing and says when the first was.
    again = _scan(app, hall.device, hall.code)
    # (the moment a row was written is the server's own, not the club clock of the test)
    written = marks[0].updated_at.replace(tzinfo=UTC).astimezone(timezones.installation_zone())
    assert again["result"] == "already"
    assert again["message"] == f"Уже відмічено о {written:%H:%M}"
    assert again["name"] == "Іван К."
    assert len(_marks(db, hall.athlete)) == 1
    assert _numbers(admin_client, membership["id"])[2] == 7

    # Both are in the audit log, by the device, and both were announced.
    rows = _scans(db)
    assert [r.changes["result"][1] for r in rows] == ["marked", "already"]
    assert all(r.entity_type == "attendance_device" for r in rows)
    assert all(r.entity_id == hall.device["id"] and r.actor_id is None for r in rows)
    assert rows[0].changes["athlete_id"][1] == hall.athlete
    assert rows[0].changes["session_id"][1] == session.id
    assert rows[0].actor_name == "QR: Рецепція"
    assert [(e.result, e.athlete_id, e.session_id) for e in events] == [
        ("marked", hall.athlete, session.id),
        ("already", hall.athlete, session.id),
    ]
    assert events[0].device_id == hall.device["id"] and events[0].member_club_id == hall.club

    # The device is seen as used.
    listed = admin_client.get(f"{API}/devices").json()
    assert listed[0]["last_used_at"] and listed[0]["url"] is None


def test_scan_joins_the_sheet_the_coach_has_saved(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    hall = Hall(admin_client)
    late = athlete(admin_client, "Спізнюк", hall.club, first="Олег")
    _members(admin_client, hall.group["id"], late)
    r = admin_client.post(
        f"{API}/sessions",
        json={
            "member_club_id": hall.club,
            "held_on": TODAY.isoformat(),
            "discipline_id": hall.discipline,
            "start_time": "18:00",
            "source": f"group:{hall.group['id']}",
            "marks": [
                {"athlete_id": hall.athlete, "status": "present"},
                {"athlete_id": late, "status": "absent"},
            ],
        },
    )
    assert r.status_code == 201, r.text
    sid = r.json()["id"]

    _at(monkeypatch, "18:20")
    # Marked by the coach already: nothing to add.
    assert _scan(app, hall.device, hall.code)["result"] == "already"
    # Absent on the coach's sheet, now at the door: the same mark becomes "present".
    assert _scan(app, hall.device, _code(admin_client, late))["result"] == "marked"
    marks = {m.athlete_id: (m.status, m.source, m.session_id) for m in _marks(db, late)}
    assert marks == {late: ("present", "qr", sid)}
    assert [(m.status, m.source) for m in _marks(db, hall.athlete)] == [("present", None)]

    # The sheet and the session's page show who came by QR code; the API says it too.
    out = {
        m["athlete_id"]: m["source"]
        for m in admin_client.get(f"{API}/sessions/{sid}").json()["marks"]
    }
    assert out == {hall.athlete: None, late: "qr"}
    assert admin_client.get(f"/attendance/sessions/{sid}").text.count("data-qr-mark") == 1
    sheet = admin_client.get(
        "/attendance",
        params={"source": f"group:{hall.group['id']}", "date": TODAY.isoformat(), "time": "18:00"},
    ).text
    assert sheet.count("data-qr-mark") == 1

    # The coach changes the mark: it is the coach's mark from then on.
    r = admin_client.patch(
        f"{API}/sessions/{sid}",
        json={"marks": [{"athlete_id": late, "status": "excused"}]},
    )
    assert r.status_code == 200, r.text
    assert [(m.status, m.source) for m in _marks(db, late)] == [("excused", None)]


@pytest.mark.parametrize(
    ("now", "result"),
    [
        ("17:29", "no_training"),  # more than half an hour before the start
        ("17:30", "marked"),
        ("19:30", "marked"),  # the last minute of the training
        ("19:31", "no_training"),
    ],
)
def test_scan_window(
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    now: str,
    result: str,
) -> None:
    hall = Hall(admin_client)
    _at(monkeypatch, now)
    told = _scan(app, hall.device, hall.code)
    assert told["result"] == result
    assert len(_marks(db, hall.athlete)) == (1 if result == "marked" else 0)
    if result == "no_training":
        assert told["message"] == "Зараз немає вашого тренування"
        assert told["name"] == "Іван К." and told["training"] == ""
        assert db.scalars(select(AttendanceSession)).all() == []


def test_scan_takes_the_nearest_start(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    hall = Hall(admin_client)
    second = _group(admin_client, hall.club, "Спаринги", discipline_id=hall.discipline)
    _slot(admin_client, second["id"], start="19:30", end="21:00")
    _members(admin_client, second["id"], hall.athlete)

    # 19:10: the first training is still on, the second begins in twenty minutes.
    _at(monkeypatch, "19:10")
    assert _scan(app, hall.device, hall.code)["training"] == "Спаринги · 19:30"
    # 18:40: only the first fits.
    qr.limiter.reset()
    _at(monkeypatch, "18:40")
    assert _scan(app, hall.device, hall.code)["training"] == "Дорослі вечір · 18:00"
    starts = sorted(
        s.start_time for s in db.scalars(select(AttendanceSession)) if s.start_time is not None
    )
    assert starts == [time(18, 0), time(19, 30)]


def test_scan_refuses_and_writes_nothing(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    hall = Hall(admin_client)
    _at(monkeypatch, "18:05")

    def refused(code: str, result: str, athlete_id: str | None = hall.athlete) -> dict[str, Any]:
        told = _scan(app, hall.device, code)
        assert told["result"] == result and told["tone"] == "error", told
        assert told["name"] == "" and told["training"] == ""
        assert db.scalars(select(AttendanceMark)).all() == []
        assert _scans(db)[-1].changes["athlete_id"][1] == athlete_id
        return told

    # Not a code at all, and a code nobody has.
    unknown = refused("hello", "unknown", None)["message"]
    assert refused("1" * qr.CODE_DIGITS, "unknown", None)["message"] == unknown

    # A replaced code: the old one is dead at once, the new one is not.
    r = admin_client.post(f"{API}/codes/{hall.athlete}/renew")
    assert r.status_code == 200, r.text
    fresh = r.json()["code"]
    assert fresh != hall.code and qr.clean_code(fresh) == fresh
    assert refused(hall.code, "unknown", None)["message"] == unknown

    # Paused and left.
    for status in ("paused", "left"):
        r = admin_client.patch(f"/api/v1/athletes/{hall.athlete}", json={"status": status})
        assert r.status_code == 200, r.text
        refused(fresh, "inactive")
    r = admin_client.patch(f"/api/v1/athletes/{hall.athlete}", json={"status": "active"})
    assert r.status_code == 200, r.text

    # «Видалені»: the same answer as for a code nobody has.
    assert admin_client.delete(f"/api/v1/athletes/{hall.athlete}").status_code == 204
    assert refused(fresh, "unknown", None)["message"] == unknown

    # Another member club of the same club: known, but not let in here.
    elsewhere = club(admin_client, "Троєщина")
    guest = athlete(admin_client, "Гість", elsewhere, first="Петро")
    refused(_code(admin_client, guest), "other_club", guest)

    # Another club of the installation: its code is nobody's code here.
    foreign = Club(name="Other Club", slug="other-club")
    db.add(foreign)
    db.flush()
    hall2 = MemberClub(club_id=foreign.id, name="Інший зал")
    db.add(hall2)
    db.flush()
    stranger = Athlete(
        club_id=foreign.id,
        member_club_id=hall2.id,
        last_name="Чужий",
        first_name="Андрій",
        birth_date=_born(20),
    )
    db.add(stranger)
    db.flush()
    db.add(AttendanceCode(club_id=foreign.id, athlete_id=stranger.id, token="7" * qr.CODE_DIGITS))
    db.commit()
    assert refused("7" * qr.CODE_DIGITS, "unknown", None)["message"] == unknown

    # Every refusal is in the audit log; none of them wrote a mark or a sheet.
    assert len(_scans(db)) == 8
    assert db.scalars(select(AttendanceSession)).all() == []


def test_scan_sends_to_the_coach_when_no_trainings_are_left(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    hall = Hall(admin_client)
    membership = _membership(admin_client, hall.athlete, _plan(admin_client, sessions=1))
    # Yesterday's training used the only one.
    r = admin_client.post(
        f"{API}/sessions",
        json={
            "member_club_id": hall.club,
            "held_on": (TODAY - timedelta(days=1)).isoformat(),
            "marks": [{"athlete_id": hall.athlete, "status": "present"}],
        },
    )
    assert r.status_code == 201, r.text
    assert _numbers(admin_client, membership["id"])[2] == 0

    _at(monkeypatch, "18:00")
    told = _scan(app, hall.device, hall.code)
    # The mark is written all the same; the device adds one neutral line and no reason.
    assert told["result"] == "marked" and told["notice"] == "Зверніться до тренера"
    assert [(m.status, m.source) for m in _marks(db, hall.athlete) if m.source] == [
        ("present", "qr")
    ]
    assert "абонемент" not in str(told).lower()


@pytest.mark.parametrize("wrapped", [True, False], ids=["ScanNotice", "plain function"])
def test_scan_notice_extension_point(
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    wrapped: bool,
) -> None:
    """A module contributes a ``ScanNotice``, or, when it does not depend on attendance
    (membership: an expired membership), the bare function under the string key."""
    hall = Hall(admin_client)
    asked: list[tuple[str, str]] = []

    def check(session: Session, club_id: str, athlete_id: str, day: Any) -> bool:
        asked.append((athlete_id, day.isoformat()))
        return True

    item: object = ScanNotice(check=check) if wrapped else check
    monkeypatch.setitem(registry.get("attendance").extensions, SCAN_NOTICE, [item])
    _at(monkeypatch, "18:00")
    told = _scan(app, hall.device, hall.code)
    assert told["result"] == "marked" and told["notice"] == "Зверніться до тренера"
    assert asked == [(hall.athlete, TODAY.isoformat())]
    assert len(_marks(db, hall.athlete)) == 1


def test_scan_rate_limit(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    hall = Hall(admin_client)
    other = _device(admin_client, hall.club, "Другий вхід")
    _at(monkeypatch, "18:00")
    monkeypatch.setattr(qr.limiter, "limit", 3)
    for _ in range(3):
        _scan(app, hall.device, "0" * qr.CODE_DIGITS)
    told = _scan(app, hall.device, hall.code, expect=429)
    assert told["result"] == "rate_limited" and told["name"] == ""
    assert _marks(db, hall.athlete) == []
    assert len(_scans(db)) == 3  # the refused one is not even looked up
    # The limit is the device's own.
    assert _scan(app, other, hall.code)["result"] == "marked"


def test_scan_is_json_only(app: FastAPI, admin_client: TestClient, db: Session) -> None:
    """What another site could send without asking (a form) is not a scan."""
    hall = Hall(admin_client)
    with TestClient(app) as kiosk:
        url = _path(hall.device) + "/scan"
        assert kiosk.post(url, data={"code": hall.code}).status_code == 415
        r = kiosk.post(url, content=b"{", headers={"Content-Type": "application/json"})
        assert r.status_code == 400
        r = kiosk.post(url, content=b"[1]", headers={"Content-Type": "application/json"})
        assert r.status_code == 200 and r.json()["result"] == "unknown"
        big = b'{"code": "' + b"1" * 5000 + b'"}'
        r = kiosk.post(url, content=big, headers={"Content-Type": "application/json"})
        assert r.status_code == 413
        assert kiosk.get(url).status_code == 405
    assert _marks(db, hall.athlete) == []


# ---- the device ----------------------------------------------------------------------------


def test_device_page_opens_without_signing_in_and_shows_nobody(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    south = club(admin_client, "Оболонь")
    aid = portal_athlete(admin_client, "Коваленко", _born(20), south)  # has a phone
    born = db.get(Athlete, aid)
    assert born is not None and born.phone == PHONE
    group = _group(admin_client, south, "Дорослі вечір")
    _slot(admin_client, group["id"], start="18:00", end="19:30")
    _members(admin_client, group["id"], aid)
    device = _device(admin_client, south)
    code = _code(admin_client, aid)
    _at(monkeypatch, "18:00")

    with TestClient(app) as kiosk:
        r = kiosk.get(_path(device))
        assert r.status_code == 200, r.text
        page = r.text
        assert "camera=(self)" in r.headers["permissions-policy"]
        assert r.headers["x-robots-tag"].startswith("noindex")
        assert r.headers["referrer-policy"] == "no-referrer"
        # No session comes with the page: only the nonce every signed-out page gets.
        assert set(kiosk.cookies.keys()) <= {"scm_pre"}
        scan = kiosk.post(_path(device) + "/scan", json={"code": code})
        # The page gave the browser no way into the program.
        assert kiosk.get("/api/v1/auth/me").status_code == 401
        assert kiosk.get(f"{API}/devices").status_code == 401
        assert kiosk.get(f"{API}/codes/{aid}").status_code == 401
    assert "Рецепція" in page and "Оболонь" in page and "data-scan-input" in page
    assert "js/attendance-scan.js" in page
    # No navigation: the only addresses on the page are its own files.
    links = re.findall(r'<a\b[^>]*href="([^"]+)"', page)
    assert [h for h in links if not h.startswith("#")] == [], links
    told = scan.json()
    assert set(told) == {"result", "tone", "name", "message", "training", "notice"}
    assert told["name"] == "Тест К."
    for text in (page, scan.text):
        assert "Коваленко" not in text
        assert PHONE not in text and PHONE[4:] not in text
        assert born.birth_date.isoformat() not in text
        assert born.birth_date.strftime("%d.%m.%Y") not in text
        assert aid not in text and code not in text
        assert "example.com" not in text


def test_device_off_new_link_and_deleted(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    hall = Hall(admin_client)
    _at(monkeypatch, "18:00")
    did = hall.device["id"]
    path = _path(hall.device)

    def dead(p: str) -> None:
        with TestClient(app) as kiosk:
            assert kiosk.get(p).status_code == 404
            assert kiosk.post(p + "/scan", json={"code": hall.code}).status_code == 404

    def alive(p: str) -> None:
        with TestClient(app) as kiosk:
            assert kiosk.get(p).status_code == 200

    alive(path)
    dead("/attendance/device/" + "x" * 43)
    # Only the hash of the link is kept.
    row = db.get(AttendanceDevice, did)
    assert row is not None and row.token_hash == qr.hash_token(path.rsplit("/", 1)[-1])
    assert path.rsplit("/", 1)[-1] not in row.token_hash

    # Switched off: dead at once; on again: the same link works.
    r = admin_client.patch(f"{API}/devices/{did}", json={"is_active": False})
    assert r.status_code == 200 and r.json()["is_active"] is False and r.json()["url"] is None
    dead(path)
    assert _marks(db, hall.athlete) == []
    assert admin_client.patch(f"{API}/devices/{did}", json={"is_active": True}).status_code == 200
    alive(path)

    # A new link: the old one is dead at once.
    r = admin_client.post(f"{API}/devices/{did}/link")
    assert r.status_code == 200, r.text
    fresh = "/attendance/device/" + r.json()["url"].rsplit("/", 1)[-1]
    assert fresh != path
    dead(path)
    alive(fresh)

    # Deleted: dead, gone from the list.
    assert admin_client.delete(f"{API}/devices/{did}").status_code == 204
    dead(fresh)
    assert admin_client.get(f"{API}/devices").json() == []
    assert _marks(db, hall.athlete) == []


def test_devices_admin_page(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Оболонь")
    page = admin_client.get(DEVICES)
    assert page.status_code == 200 and "Пристроїв ще немає" in page.text
    assert f'href="{DEVICES}"' in page.text  # the tab of the admin area
    token = page_csrf(admin_client, DEVICES)

    # A name is needed, and a member club of this club.
    r = admin_client.post(DEVICES, data={"csrf_token": token, "name": " ", "member_club_id": south})
    assert r.status_code == 422 and "Вкажіть назву пристрою" in r.text
    r = admin_client.post(
        DEVICES, data={"csrf_token": token, "name": "Вхід", "member_club_id": "x"}
    )
    assert r.status_code == 422
    assert db.scalars(select(AttendanceDevice)).all() == []

    r = admin_client.post(
        DEVICES,
        data={"csrf_token": token, "name": "Рецепція", "member_club_id": south},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == DEVICES
    assert "/attendance/device/" not in r.headers["location"]
    # The link is shown once, on the next view; later the page only lists the device.
    first = admin_client.get(DEVICES).text
    found = re.search(r'data-copy="([^"]+/attendance/device/[\w-]{40,})"', first)
    assert found and "data-device-link" in first and "Ще не було" in first
    with TestClient(app) as kiosk:
        assert (
            kiosk.get("/attendance/device/" + found.group(1).rsplit("/", 1)[-1]).status_code == 200
        )
    admin_client.cookies.delete("scm_device_link")
    later = admin_client.get(DEVICES).text
    assert "data-device-link" not in later and "/attendance/device/" not in later
    assert "Рецепція" in later and "Оболонь" in later

    device = db.scalars(select(AttendanceDevice)).one()
    r = admin_client.post(
        f"{DEVICES}/{device.id}/toggle", data={"csrf_token": token}, follow_redirects=False
    )
    assert r.status_code == 303
    db.expire_all()
    assert device.is_active is False
    assert "Вимкнено" in admin_client.get(DEVICES).text
    r = admin_client.post(
        f"{DEVICES}/{device.id}/link", data={"csrf_token": token}, follow_redirects=False
    )
    assert r.status_code == 303
    assert "data-device-link" in admin_client.get(DEVICES).text
    r = admin_client.post(
        f"{DEVICES}/{device.id}/delete", data={"csrf_token": token}, follow_redirects=False
    )
    assert r.status_code == 303
    assert "Пристроїв ще немає" in admin_client.get(DEVICES).text
    # Creating, switching off, the new link and deleting are in the audit log; the hash
    # of the link is not.
    db.expire_all()
    rows = list(db.scalars(select(AuditLog).where(AuditLog.entity_type == "attendance_device")))
    assert {r.action for r in rows} == {"create", "update", "new_link", "delete"}
    assert all("token_hash" not in (r.changes or {}) for r in rows)

    # Administrators only, whatever a coach has been granted.
    set_level(admin_client, seed, "attendance", "write")
    assert coach_client.get(DEVICES).status_code == 403
    assert coach_client.get(f"{API}/devices").status_code == 403
    r = coach_client.post(f"{API}/devices", json={"name": "Мій", "member_club_id": south})
    assert r.status_code == 403
    assert f'href="{DEVICES}"' not in coach_client.get("/attendance").text
    with TestClient(app) as anonymous:
        assert anonymous.get(f"{API}/devices").status_code == 401
        assert anonymous.get(DEVICES, follow_redirects=False).status_code in (303, 401)


# ---- the code: staff ------------------------------------------------------------------------


def test_code_card_and_renewal(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Оболонь", [seed.coach.id])
    north = club(admin_client, "Троєщина")
    aid = portal_athlete(admin_client, "Коваленко", _born(20), south)
    hidden = athlete(admin_client, "Схований", north)

    code = _code(admin_client, aid)
    assert re.fullmatch(r"\d{40}", code)
    assert _code(admin_client, aid) == code  # made once, then the same
    row = db.scalars(select(AttendanceCode)).one()
    assert (row.athlete_id, row.token, row.club_id) == (aid, code, seed.club.id)

    # The card: the name, the club's mark, the QR code; no phone, no birth date.
    card = admin_client.get(f"/attendance/codes/{aid}")
    assert card.status_code == 200, card.text
    assert "data-attendance-qr" in card.text and "<svg" in card.text
    assert "data-code-renew" in card.text
    assert PHONE not in card.text and code not in card.text
    # The profile leads to it.
    assert f'href="/attendance/codes/{aid}"' in admin_client.get(f"/athletes/{aid}").text

    # A coach who reads attendance and contacts sees the card of an athlete of their
    # club, but may not replace the code without the write right.
    set_level(admin_client, seed, "attendance", "read")
    set_level(admin_client, seed, "athlete.contacts", "read")
    assert coach_client.get(f"/attendance/codes/{aid}").status_code == 200
    assert "data-code-renew" not in coach_client.get(f"/attendance/codes/{aid}").text
    assert coach_client.get(f"{API}/codes/{aid}").json()["code"] == code
    assert coach_client.post(f"{API}/codes/{aid}/renew").status_code == 403
    token = page_csrf(coach_client, "/attendance")
    r = coach_client.post(f"/attendance/codes/{aid}/renew", data={"csrf_token": token})
    assert r.status_code == 403
    # Not an athlete of another member club.
    assert coach_client.get(f"{API}/codes/{hidden}").status_code == 404
    assert coach_client.get(f"/attendance/codes/{hidden}").status_code == 404
    assert coach_client.post(f"{API}/codes/{hidden}/renew").status_code in (403, 404)

    # Without contacts the card is not for this coach, and the profile does not offer it.
    set_level(admin_client, seed, "athlete.contacts", "none")
    assert coach_client.get(f"{API}/codes/{aid}").status_code == 403
    assert coach_client.get(f"/attendance/codes/{aid}").status_code == 403
    assert f"/attendance/codes/{aid}" not in coach_client.get(f"/athletes/{aid}").text
    set_level(admin_client, seed, "athlete.contacts", "read")
    set_level(admin_client, seed, "attendance", "none")
    assert coach_client.get(f"{API}/codes/{aid}").status_code == 403

    # With the write right: a new code, the old one is gone, the change is in the log
    # without the code itself.
    set_level(admin_client, seed, "attendance", "write")
    token = page_csrf(coach_client, "/attendance")
    r = coach_client.post(
        f"/attendance/codes/{aid}/renew", data={"csrf_token": token}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"] == f"/attendance/codes/{aid}"
    fresh = _code(admin_client, aid)
    assert fresh != code
    db.expire_all()
    assert [c.token for c in db.scalars(select(AttendanceCode))] == [fresh]
    rows = list(db.scalars(select(AuditLog).where(AuditLog.entity_type == "attendance_code")))
    assert "renew" in {r.action for r in rows}
    assert all(code not in str(r.changes) and fresh not in str(r.changes) for r in rows)

    with TestClient(app) as anonymous:
        assert anonymous.get(f"{API}/codes/{aid}").status_code == 401
        assert anonymous.post(f"{API}/codes/{aid}/renew").status_code in (401, 403)


# ---- the code: the cabinet ------------------------------------------------------------------


def test_cabinet_shows_own_code_only(app: FastAPI, admin_client: TestClient, db: Session) -> None:
    south = club(admin_client, "Оболонь")
    mine = portal_athlete(admin_client, "Власний", _born(20), south)
    other = portal_athlete(admin_client, "Сусід", _born(21), south)
    cabinet = _join(app, _invite(admin_client, mine, "self")["url"], "vlasnyi_qr")

    # No entrance device yet: the code is in the cabinet all the same (the module is on),
    # made by the first view.
    assert db.scalars(select(AttendanceCode)).all() == []
    page = cabinet.get("/my").text
    shown = re.findall(r'data-attendance-code="(\d+)"', page)
    assert shown == [_code(admin_client, mine)]
    assert 'data-portal-card="attendance_code"' in page and "QR-код для входу" in page
    assert _code(admin_client, other) not in page

    # The cabinet's account reaches nobody's code through the staff routes, its own
    # included, and cannot replace one.
    for aid in (mine, other):
        assert cabinet.get(f"{API}/codes/{aid}").status_code in (403, 404)
        assert cabinet.get(f"/attendance/codes/{aid}", follow_redirects=False).status_code in (
            303,
            403,
            404,
        )
        assert cabinet.post(f"{API}/codes/{aid}/renew").status_code in (403, 404)
    assert cabinet.get(f"{API}/devices").status_code in (403, 404)
    db.expire_all()
    assert {c.athlete_id: c.token for c in db.scalars(select(AttendanceCode))}[mine] == shown[0]

    # A device switched on and then off again changes nothing for the cabinet.
    device = _device(admin_client, south)
    assert re.findall(r'data-attendance-code="(\d+)"', cabinet.get("/my").text) == shown
    r = admin_client.patch(f"{API}/devices/{device['id']}", json={"is_active": False})
    assert r.status_code == 200
    assert re.findall(r'data-attendance-code="(\d+)"', cabinet.get("/my").text) == shown


def _between(page: str, start: str, end: str) -> str:
    return page[page.index(start) : page.index(end, page.index(start))]


def test_cabinet_code_is_folded_into_a_button(app: FastAPI, admin_client: TestClient) -> None:
    south = club(admin_client, "Оболонь")
    aid = portal_athlete(admin_client, "Власний", _born(20), south)
    cabinet = _join(app, _invite(admin_client, aid, "self")["url"], "zghornutyi_qr")
    page = cabinet.get("/my").text
    block = _between(page, 'data-portal-card="attendance_code"', "</section>")

    # Folded: a real button that says what it opens and that it is closed now.
    toggle = re.search(r"<button[^>]*data-attendance-qr-toggle[^>]*>", block)
    assert toggle is not None
    tag = toggle.group(0)
    assert 'type="button"' in tag and 'aria-expanded="false"' in tag
    assert ':aria-expanded="open.toString()"' in tag and 'aria-haspopup="dialog"' in tag
    controls = re.search(r'aria-controls="([^"]+)"', tag)
    assert controls is not None
    assert "Показати QR-код" in block

    # The large code is in a dialog that starts hidden and folds back on Escape, on a tap
    # on the code and on "Close".
    dialog = re.search(rf'<div id="{controls.group(1)}"[^>]*>', block)
    assert dialog is not None
    assert 'role="dialog"' in dialog.group(0) and 'aria-modal="true"' in dialog.group(0)
    assert 'x-show="open"' in block and "x-cloak" in block and "x-teleport" in block
    assert '@keydown.escape.window="hide()"' in block
    # (``[&>svg]`` classes hold a ``>``: the tag runs up to the code itself.)
    code_button = re.search(r'<button[^<]*data-attendance-code="\d+">', block)
    assert code_button is not None
    assert 'aria-label="Згорнути QR-код"' in code_button.group(0)
    assert '@click="hide()"' in code_button.group(0)
    assert "data-attendance-qr-close" in block and "Закрити" in block


def test_cabinet_code_is_gone_for_one_who_left_and_stays_on_a_pause(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    south = club(admin_client, "Оболонь")
    aid = portal_athlete(admin_client, "Власний", _born(20), south)
    cabinet = _join(app, _invite(admin_client, aid, "self")["url"], "vybuv_qr")
    card = 'data-portal-card="attendance_code"'

    def status(value: str) -> None:
        r = admin_client.patch(f"/api/v1/athletes/{aid}", json={"status": value})
        assert r.status_code == 200, r.text

    status("paused")  # a pause: the code as before
    page = cabinet.get("/my")
    assert page.status_code == 200
    assert card in page.text and re.findall(r'data-attendance-code="(\d+)"', page.text)

    status("left")  # «Вибув»: no card at all
    page = cabinet.get("/my")
    assert page.status_code == 200
    assert card not in page.text and "data-attendance-code" not in page.text
    assert "data-attendance-qr-toggle" not in page.text

    status("active")  # back: the same code again
    assert card in cabinet.get("/my").text


def test_one_who_left_gets_no_code_made_by_the_cabinet(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    south = club(admin_client, "Оболонь")
    aid = portal_athlete(admin_client, "Власний", _born(20), south)
    cabinet = _join(app, _invite(admin_client, aid, "self")["url"], "vybuv_bez_kodu")
    r = admin_client.patch(f"/api/v1/athletes/{aid}", json={"status": "left"})
    assert r.status_code == 200, r.text
    assert cabinet.get("/my").status_code == 200
    db.expire_all()
    assert [c for c in db.scalars(select(AttendanceCode)) if c.athlete_id == aid] == []


# ---- the module switch ----------------------------------------------------------------------


def test_attendance_off_takes_qr_away(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    south = club(admin_client, "Оболонь")
    aid = portal_athlete(admin_client, "Власний", _born(20), south)
    cabinet = _join(app, _invite(admin_client, aid, "self")["url"], "bez_qr")
    device = _device(admin_client, south)
    code = _code(admin_client, aid)
    assert "data-attendance-code" in cabinet.get("/my").text

    disable_module(admin_client, "attendance")
    with TestClient(app) as kiosk:
        assert kiosk.get(_path(device)).status_code == 404
        assert kiosk.post(_path(device) + "/scan", json={"code": code}).status_code == 404
    for url in (f"{API}/codes/{aid}", f"{API}/devices", f"/attendance/codes/{aid}", DEVICES):
        assert admin_client.get(url).status_code == 404, url
    assert admin_client.post(f"{API}/codes/{aid}/renew").status_code == 404
    r = admin_client.post(f"{API}/devices", json={"name": "Вхід", "member_club_id": south})
    assert r.status_code == 404
    assert "data-attendance-code" not in cabinet.get("/my").text
    profile = admin_client.get(f"/athletes/{aid}").text
    assert "/attendance/codes/" not in profile
    assert DEVICES not in admin_client.get("/admin/users").text
    assert _scans(db) == [] and _marks(db, aid) == []


# ---- small things ---------------------------------------------------------------------------


def test_code_and_token_shapes() -> None:
    codes = {qr.new_code() for _ in range(50)}
    assert len(codes) == 50 and all(re.fullmatch(r"\d{40}", c) for c in codes)
    assert 10**qr.CODE_DIGITS >= 2**128
    assert qr.clean_code(f" {'12' * 20}\r\n") == "12" * 20
    assert qr.clean_code("12" * 19) is None and qr.clean_code(None) is None
    assert qr.clean_code("١" * 40) is None  # digits of another script are not a code
    assert len(qr.new_device_token()) >= 43
    svg = qr.qr_svg("12" * 20)
    assert svg.startswith("<svg") and "<script" not in svg and "width=" not in svg


def test_fitting_training() -> None:
    def slot(start: str, end: str, source: str = "group:a") -> qr.Slot:
        return qr.Slot(
            source, source, "c", None, time.fromisoformat(start), time.fromisoformat(end)
        )

    evening = slot("18:00", "19:30")
    late = slot("19:30", "21:00", "group:b")
    assert qr.fitting([], time(18, 0)) is None
    assert qr.fitting([evening], time(17, 29)) is None
    assert qr.fitting([evening], time(17, 30)) == evening
    assert qr.fitting([evening, late], time(19, 0)) == late  # the nearer start
    assert qr.fitting([evening, late], time(18, 44)) == evening
    assert qr.fitting([evening, late], time(21, 1)) is None
    # A roster source that does not say when a training ends: an hour and a half.
    assert qr._end(time(18, 0), "") == time(19, 30)
    assert qr._end(time(18, 0), "20:15") == time(20, 15)
    assert qr._end(time(23, 0), "") == time(23, 59)


def test_access_log_hides_the_device_token() -> None:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:1", "POST", "/attendance/device/SeCrEt-Token_123/scan", "1.1", 200),
        None,
    )
    assert MaskDeviceToken().filter(record)
    line = record.getMessage()
    assert "SeCrEt" not in line and "/attendance/device/***/scan" in line


# ---- review additions -------------------------------------------------------------------


def test_scan_follows_the_clubs_own_clock(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window of a training is read on the club's clock, not the installation's."""
    hall = Hall(admin_client)
    installation = timezones.installation_zone()
    probe = datetime.combine(TODAY, time(12, 0))
    zone_name = "America/New_York"
    offset = probe.replace(tzinfo=installation).utcoffset()
    if offset is not None:
        other = probe.replace(tzinfo=ZoneInfo(zone_name)).utcoffset()
        if other is not None and abs((offset - other).total_seconds()) < 3 * 3600:
            zone_name = "Asia/Tokyo"
    zone = ZoneInfo(zone_name)
    admin = Actor(seed.admin.id, "Admin", seed.club.id, Role.ADMIN)
    ClubOptions(db, seed.club.id).set(options.TIMEZONE, zone_name, admin)
    db.commit()
    try:
        # 18:05 in the club; a very different hour in the installation's zone.
        local = datetime.combine(TODAY, time(18, 5), zone)
        monkeypatch.setattr(clock, "_utcnow", lambda: local.astimezone(UTC))
        told = _scan(app, hall.device, hall.code)
        assert told["result"] == "marked", told
        assert told["training"] == "Дорослі вечір · 18:00"
        session = db.scalars(select(AttendanceSession)).one()
        assert session.held_on == TODAY and session.start_time == time(18, 0)
    finally:
        options.reset_cache()


def test_scan_at_another_member_clubs_device_writes_nothing(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The athlete's own training is on now, but at another member club: the device of
    this member club does not mark it."""
    hall = Hall(admin_client)
    elsewhere = club(admin_client, "Троєщина")
    door = _device(admin_client, elsewhere, "Вхід Троєщина")
    _at(monkeypatch, "18:05")
    told = _scan(app, door, hall.code)
    assert told["result"] == "other_club" and told["name"] == "" and told["training"] == ""
    assert _marks(db, hall.athlete) == []
    assert db.scalars(select(AttendanceSession)).all() == []
    # The device of the athlete's own member club still marks it.
    assert _scan(app, hall.device, hall.code)["result"] == "marked"


def test_another_clubs_administrator_reaches_no_device_and_no_code(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    hall = Hall(admin_client)
    other = Club(name="Other Club", slug="other-club-qr")
    db.add(other)
    db.flush()
    stranger_admin = add_user(db, other, "admin-other-qr", ADMIN_PASSWORD, Role.ADMIN)
    # The scanners page needs admin.options; with it he still sees only his own club.
    db.add(
        PermissionGrant(
            club_id=other.id, user_id=stranger_admin.id, resource="admin.options", level="write"
        )
    )
    db.commit()
    did = hall.device["id"]
    with TestClient(app) as stranger:
        web_login(stranger, "admin-other-qr", ADMIN_PASSWORD)
        assert stranger.get(f"{API}/devices").json() == []
        assert f'data-device="{did}"' not in stranger.get(DEVICES).text
        r = stranger.patch(f"{API}/devices/{did}", json={"is_active": False})
        assert r.status_code == 404
        assert stranger.post(f"{API}/devices/{did}/link").status_code == 404
        assert stranger.delete(f"{API}/devices/{did}").status_code == 404
        token = page_csrf(stranger, DEVICES)
        for action in ("toggle", "link", "delete"):
            r = stranger.post(
                f"{DEVICES}/{did}/{action}", data={"csrf_token": token}, follow_redirects=False
            )
            assert r.status_code == 404, (action, r.status_code)
        # A device for a member club of another club cannot be made either.
        r = stranger.post(f"{API}/devices", json={"name": "Чужий", "member_club_id": hall.club})
        assert r.status_code == 422
        # Nor the code of an athlete of another club.
        assert stranger.get(f"{API}/codes/{hall.athlete}").status_code == 404
        assert stranger.get(f"/attendance/codes/{hall.athlete}").status_code == 404
        assert stranger.post(f"{API}/codes/{hall.athlete}/renew").status_code == 404
    # The device and the code are as they were.
    _at(monkeypatch, "18:00")
    assert _scan(app, hall.device, hall.code)["result"] == "marked"
    assert len(db.scalars(select(AttendanceDevice)).all()) == 1


def test_parent_cabinet_shows_the_childs_code_only(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    south = club(admin_client, "Оболонь")
    child = portal_athlete(admin_client, "Дитина", _born(10), south)
    stranger = portal_athlete(admin_client, "Сусід", _born(11), south)
    _device(admin_client, south)
    parent = _join(app, _invite(admin_client, child, "parent")["url"], "mama_qr")
    page = parent.get("/my").text
    shown = re.findall(r'data-attendance-code="(\d+)"', page)
    assert shown == [_code(admin_client, child)]
    assert _code(admin_client, stranger) not in page
    assert parent.get(f"{API}/codes/{child}").status_code in (403, 404)


def test_scan_counts_until_the_end_the_schedule_gives(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A roster source that names the end of a training (``Training.end``) is believed:
    a training of 18:00-21:00 still takes a scan at 20:00, long after the 90 minutes a
    training without an end is taken for."""
    hall = Hall(admin_client)
    groups = registry.get("groups").extensions
    source = groups[ROSTER_SOURCE][0]
    assert source.trainings is not None
    day_trainings = source.trainings

    def with_end(session: Session, ctx: Any, day: Any) -> list[Any]:
        return [dataclasses.replace(t, end="21:00") for t in day_trainings(session, ctx, day)]

    _at(monkeypatch, "20:00")
    assert _scan(app, hall.device, hall.code)["result"] == "no_training"
    monkeypatch.setitem(groups, ROSTER_SOURCE, [dataclasses.replace(source, trainings=with_end)])
    told = _scan(app, hall.device, hall.code)
    assert told["result"] == "marked" and told["training"] == "Дорослі вечір · 18:00"
    _at(monkeypatch, "21:01")
    qr.limiter.reset()
    assert _scan(app, hall.device, hall.code)["result"] == "no_training"


def test_scans_in_two_server_processes_start_one_sheet(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another server process scans a second athlete of the same training and has not
    committed yet. This process's scan waits for it and then joins the sheet it started:
    one session, two marks, never two sessions of one training."""
    hall = Hall(admin_client)
    second = athlete(admin_client, "Петренко", hall.club, first="Олег")
    _members(admin_client, hall.group["id"], second)
    second_code = _code(admin_client, second)
    _at(monkeypatch, "18:00")

    other = get_db().session()  # the other process: its own connection, no shared lock
    try:
        device = qr.device_by_token(other, _path(hall.device).rsplit("/", 1)[-1])
        assert device is not None
        assert qr.scan(other, device, second_code).result == "marked"
        answers: list[dict[str, Any]] = []
        worker = threading.Thread(target=lambda: answers.append(_scan(app, hall.device, hall.code)))
        worker.start()
        worker.join(0.5)
        assert worker.is_alive()  # waiting for the other process's write lock
        other.commit()
    finally:
        other.close()
    worker.join(10)
    assert [a["result"] for a in answers] == ["marked"]
    db.expire_all()
    sessions = db.scalars(select(AttendanceSession)).all()
    assert len(sessions) == 1
    assert {m.athlete_id for m in sessions[0].marks} == {hall.athlete, second}


def test_scan_in_the_audit_log_names_its_fields(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    hall = Hall(admin_client)
    _at(monkeypatch, "18:00")
    _scan(app, hall.device, hall.code)
    html = admin_client.get("/admin/audit?entity_type=attendance_device").text
    for field, label in (
        ("result", "Результат"),
        ("athlete_id", "Спортсмен"),
        ("session_id", "Тренування"),
    ):
        assert f">{label}</th>" in html and f">{field}<" not in html


# ---- after the independent review --------------------------------------------------------


def test_scan_does_not_undo_the_coachs_correction(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The card was scanned, then the coach set the athlete absent (the athlete left, or a
    friend scanned the card): the same card at the door changes nothing any more and uses
    up no second training of the membership."""
    hall = Hall(admin_client)
    membership = _membership(admin_client, hall.athlete, _plan(admin_client, sessions=8))
    events: list[AttendanceScanned] = []
    bus.subscribe(AttendanceScanned, events.append)
    _at(monkeypatch, "18:02")
    assert _scan(app, hall.device, hall.code)["result"] == "marked"
    sid = _marks(db, hall.athlete)[0].session_id
    assert _numbers(admin_client, membership["id"])[2] == 7

    for status in ("absent", "excused"):
        r = admin_client.patch(
            f"{API}/sessions/{sid}",
            json={"marks": [{"athlete_id": hall.athlete, "status": status}]},
        )
        assert r.status_code == 200, r.text
        told = _scan(app, hall.device, hall.code)
        assert told["result"] == "by_coach" and told["tone"] == "warning", told
        assert told["message"] == "Тренер уже поставив іншу позначку. Зверніться до тренера."
        assert told["name"] == "Іван К." and told["notice"] == ""
        assert [(m.status, m.source) for m in _marks(db, hall.athlete)] == [(status, None)]
    assert _numbers(admin_client, membership["id"])[2] == 8
    assert [r.changes["result"][1] for r in _scans(db)] == ["marked", "by_coach", "by_coach"]
    assert [e.result for e in events] == ["marked", "by_coach", "by_coach"]

    # The coach sets the athlete present again: an ordinary "already" from then on.
    r = admin_client.patch(
        f"{API}/sessions/{sid}",
        json={"marks": [{"athlete_id": hall.athlete, "status": "present"}]},
    )
    assert r.status_code == 200, r.text
    assert _scan(app, hall.device, hall.code)["result"] == "already"


def test_a_latecomer_absent_on_the_saved_sheet_is_still_marked(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a correction of a scan's mark wins over the card: another athlete's scan,
    and the coach's "absent" for somebody who has not come yet, do not."""
    hall = Hall(admin_client)
    late = athlete(admin_client, "Спізнюк", hall.club, first="Олег")
    _members(admin_client, hall.group["id"], late)
    _at(monkeypatch, "18:00")
    assert _scan(app, hall.device, hall.code)["result"] == "marked"
    sid = _marks(db, hall.athlete)[0].session_id
    r = admin_client.patch(
        f"{API}/sessions/{sid}", json={"marks": [{"athlete_id": late, "status": "absent"}]}
    )
    assert r.status_code == 200, r.text
    _at(monkeypatch, "18:25")
    assert _scan(app, hall.device, _code(admin_client, late))["result"] == "marked"
    assert [(m.status, m.source) for m in _marks(db, late)] == [("present", "qr")]


def test_a_scan_that_meets_the_coachs_save_is_audited(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The coach saved the same mark at the same moment: the scan is rolled back (409),
    and the audit log still keeps the attempt."""
    hall = Hall(admin_client)
    real_scan = qr.scan

    def racing(session: Session, device: AttendanceDevice, raw: object, **kw: Any) -> Any:
        outcome = real_scan(session, device, raw, **kw)
        # The coach's row for the same athlete and sheet, written in between.
        session.add(
            AttendanceMark(
                club_id=device.club_id,
                session_id=outcome.session_id,
                athlete_id=hall.athlete,
                status="present",
            )
        )
        return outcome

    monkeypatch.setattr(qr, "scan", racing)
    _at(monkeypatch, "18:00")
    assert _scan(app, hall.device, hall.code, expect=409) == {"detail": "conflict"}
    assert _marks(db, hall.athlete) == []
    rows = _scans(db)
    assert [(r.summary, r.changes) for r in rows] == [("conflict", {"result": [None, "conflict"]})]
    assert rows[0].entity_id == hall.device["id"] and rows[0].actor_name == "QR: Рецепція"


def test_unknown_links_and_scans_over_the_limit_do_not_wait_for_the_scan_lock(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A flood of scans with a made-up link, or over a device's limit, is answered at once:
    it does not queue behind the lock the real scans of this process share."""
    hall = Hall(admin_client)
    monkeypatch.setattr(qr.limiter, "limit", 1)
    _at(monkeypatch, "18:00")
    assert _scan(app, hall.device, "0" * qr.CODE_DIGITS)["result"] == "unknown"
    answers: list[int] = []

    def flood() -> None:
        with TestClient(app) as kiosk:
            for path in ("/attendance/device/made-up/scan", _path(hall.device) + "/scan"):
                answers.append(kiosk.post(path, json={"code": hall.code}).status_code)

    assert qr_routes._SCAN_LOCK.acquire(timeout=5)
    try:
        worker = threading.Thread(target=flood)
        worker.start()
        worker.join(30)
        assert not worker.is_alive()
    finally:
        qr_routes._SCAN_LOCK.release()
    worker.join(10)
    assert answers == [404, 429]
    assert len(_scans(db)) == 1


def _plain_routes(app: FastAPI) -> set[str]:
    """Every route of the application that is a plain Starlette ``Route`` (not FastAPI's
    ``APIRoute``): such a route skips the dependencies of its router, the core's module
    guard among them, and the cabinet wall test does not see it."""
    found: set[str] = set()
    seen: set[int] = set()

    def walk(obj: object) -> None:
        if id(obj) in seen:
            return
        seen.add(id(obj))
        for attr in ("routes", "router", "original_router", "app"):
            sub = getattr(obj, attr, None)
            if sub is None:
                continue
            for item in sub if isinstance(sub, list) else [sub]:
                if isinstance(item, Route) and not isinstance(item, APIRoute):
                    found.add(item.path)
                walk(item)

    walk(app.router)
    return found


def test_the_device_routes_are_the_only_plain_routes_of_the_modules(app: FastAPI) -> None:
    """The device pages open without signing in on purpose; nothing else of a module may
    slip past the module guard and the cabinet wall the same way unnoticed."""
    device = qr_routes.DEVICE_PATH + "/{token}"
    assert _plain_routes(app) == {"/api/v1/openapi.json", device, device + "/scan"}


# ---- independent QA: the refused side of device management --------------------------------


def test_a_coach_changes_no_device_through_the_web_or_the_api(
    app: FastAPI,
    admin_client: TestClient,
    coach_client: TestClient,
    db: Session,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Switching off, a new link and deleting are for administrators only, also when a
    coach writes attendance and names a device by its id."""
    hall = Hall(admin_client)
    did = hall.device["id"]
    set_level(admin_client, seed, "attendance", "write")
    assert coach_client.patch(f"{API}/devices/{did}", json={"is_active": False}).status_code == 403
    assert coach_client.post(f"{API}/devices/{did}/link").status_code == 403
    assert coach_client.delete(f"{API}/devices/{did}").status_code == 403
    token = page_csrf(coach_client, "/attendance")
    for action in ("toggle", "link", "delete"):
        r = coach_client.post(
            f"{DEVICES}/{did}/{action}", data={"csrf_token": token}, follow_redirects=False
        )
        assert r.status_code == 403, (action, r.status_code)
    r = coach_client.post(
        DEVICES,
        data={"csrf_token": token, "name": "Мій вхід", "member_club_id": hall.club},
        follow_redirects=False,
    )
    assert r.status_code == 403
    db.expire_all()
    devices = db.scalars(select(AttendanceDevice)).all()
    assert [(d.id, d.is_active, d.deleted_at) for d in devices] == [(did, True, None)]
    # The link the administrator handed out still works.
    _at(monkeypatch, "18:00")
    assert _scan(app, hall.device, hall.code)["result"] == "marked"


def test_the_cabinet_and_an_anonymous_visitor_manage_no_device(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    south = club(admin_client, "Оболонь")
    mine = portal_athlete(admin_client, "Власний", _born(20), south)
    device = _device(admin_client, south)
    did = device["id"]
    cabinet = _join(app, _invite(admin_client, mine, "self")["url"], "kabinet_qr_dev")
    assert cabinet.get(DEVICES, follow_redirects=False).status_code in (303, 403, 404)
    assert cabinet.patch(f"{API}/devices/{did}", json={"is_active": False}).status_code in (
        403,
        404,
    )
    assert cabinet.post(f"{API}/devices/{did}/link").status_code in (403, 404)
    assert cabinet.delete(f"{API}/devices/{did}").status_code in (403, 404)
    r = cabinet.post(f"{API}/devices", json={"name": "Мій", "member_club_id": south})
    assert r.status_code in (403, 404)
    with TestClient(app) as anonymous:
        assert anonymous.patch(f"{API}/devices/{did}", json={"is_active": False}).status_code in (
            401,
            403,
        )
        assert anonymous.post(f"{API}/devices/{did}/link").status_code in (401, 403)
        assert anonymous.delete(f"{API}/devices/{did}").status_code in (401, 403)
        for action in ("toggle", "link", "delete"):
            r = anonymous.post(f"{DEVICES}/{did}/{action}", follow_redirects=False)
            assert r.status_code in (303, 401, 403), (action, r.status_code)
    db.expire_all()
    row = db.get(AttendanceDevice, did)
    assert row is not None and row.is_active and row.deleted_at is None
    assert row.token_hash == qr.hash_token(_path(device).rsplit("/", 1)[-1])
    with TestClient(app) as kiosk:
        assert kiosk.get(_path(device)).status_code == 200


def test_the_device_of_a_deleted_member_club_is_dead(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    hall = club(admin_client, "Тимчасовий зал")
    device = _device(admin_client, hall)
    with TestClient(app) as kiosk:
        assert kiosk.get(_path(device)).status_code == 200
    token = page_csrf(admin_client, "/admin/member-clubs")
    r = admin_client.post(
        f"/admin/member-clubs/{hall}/delete", data={"csrf_token": token}, follow_redirects=False
    )
    assert r.status_code == 303, r.text
    db.expire_all()
    gone = db.get(MemberClub, hall)
    assert gone is not None and gone.deleted_at is not None
    with TestClient(app) as kiosk:
        assert kiosk.get(_path(device)).status_code == 404
        r = kiosk.post(_path(device) + "/scan", json={"code": "0" * qr.CODE_DIGITS})
        assert r.status_code == 404
    assert _scans(db) == []


def test_a_scanned_code_is_never_echoed_and_a_repeat_scan_uses_nothing(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Five scans of the same card during one training (a queue, a camera that sees the
    card again): one mark, one training of the membership, no code in any answer."""
    hall = Hall(admin_client)
    membership = _membership(admin_client, hall.athlete, _plan(admin_client, sessions=8))
    _at(monkeypatch, "18:10")
    answers = [_scan(app, hall.device, hall.code) for _ in range(5)]
    assert [a["result"] for a in answers] == ["marked"] + ["already"] * 4
    assert all(hall.code not in str(a) and hall.athlete not in str(a) for a in answers)
    assert len(_marks(db, hall.athlete)) == 1
    assert len(db.scalars(select(AttendanceSession)).all()) == 1
    assert _numbers(admin_client, membership["id"])[2] == 7
    # Later the same day, outside the training: no second session, nothing used.
    _at(monkeypatch, "20:30")
    assert _scan(app, hall.device, hall.code)["result"] == "no_training"
    assert _numbers(admin_client, membership["id"])[2] == 7
