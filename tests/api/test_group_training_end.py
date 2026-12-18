"""The length of a training comes from the group's schedule: the end the coach sets on
the slot (90 minutes after the start unless said otherwise) is the end the attendance
module gets, so a QR scan at the entrance counts until then."""

from __future__ import annotations

import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import Actor, ClubContext
from app.core.models import Role
from app.modules.attendance import qr
from app.modules.groups.models import TrainingSlot
from app.modules.groups.service import DEFAULT_LENGTH, day_trainings, default_end
from tests.api.conftest_b import athlete, club, discipline
from tests.api.test_attendance_qr import _at, _code, _device, _scan
from tests.api.test_groups import WEEKDAY, _group, _members, _slot
from tests.conftest import Seed, club_day, page_csrf

TODAY = club_day()


def test_the_default_end_is_ninety_minutes_later_on_the_same_day() -> None:
    assert DEFAULT_LENGTH == 90
    assert default_end("18:00") == "19:30" and default_end("09:45") == "11:15"
    assert default_end("23:00") == "23:59"


def test_the_trainings_of_the_day_end_when_the_slot_ends(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Оболонь")
    g = _group(admin_client, home, "Дорослі вечір")
    _slot(admin_client, g["id"], start="18:00", end="21:00")
    _members(admin_client, g["id"], athlete(admin_client, "Коваленко", home))
    admin = Actor(seed.admin.id, "Admin", seed.club.id, Role.ADMIN)
    found = day_trainings(db, ClubContext(seed.club.id, admin), TODAY)
    found = [t for t in found if t.label == "Дорослі вечір"]
    assert [(t.time, t.end) for t in found] == [("18:00", "21:00")]


@pytest.mark.parametrize(
    ("now", "result"),
    [("17:30", "marked"), ("20:30", "marked"), ("21:00", "marked"), ("21:01", "no_training")],
)
def test_a_qr_scan_counts_until_the_end_of_the_slot(
    app: FastAPI,
    admin_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    now: str,
    result: str,
) -> None:
    """18:00-21:00 on the schedule: a scan at 20:30 is long after the 90 minutes a
    training without an end is taken for, and still counts."""
    qr.limiter.reset()
    home = club(admin_client, "Оболонь")
    g = _group(admin_client, home, "Дорослі вечір", discipline_id=discipline(admin_client))
    _slot(admin_client, g["id"], start="18:00", end="21:00")
    who = athlete(admin_client, "Коваленко", home, first="Іван")
    _members(admin_client, g["id"], who)
    device, code = _device(admin_client, home), _code(admin_client, who)
    _at(monkeypatch, now)
    assert _scan(app, device, code)["result"] == result


def test_a_slot_without_an_end_lasts_ninety_minutes(admin_client: TestClient) -> None:
    g = _group(admin_client, club(admin_client, "Північ"))
    url = f"/api/v1/groups/{g['id']}/slots"
    r = admin_client.post(url, json={"weekday": 1, "starts_at": "18:00"})
    assert r.status_code == 201, r.text
    assert (r.json()["starts_at"], r.json()["ends_at"]) == ("18:00", "19:30")
    r = admin_client.post(url, json={"weekday": 2, "starts_at": "23:00", "ends_at": ""})
    assert r.status_code == 201 and r.json()["ends_at"] == "23:59"
    # An end of the coach's own is kept; a wrong one is still refused.
    r = admin_client.post(url, json={"weekday": 3, "starts_at": "10:00", "ends_at": "12:00"})
    assert r.status_code == 201 and r.json()["ends_at"] == "12:00"
    r = admin_client.post(url, json={"weekday": 4, "starts_at": "10:00", "ends_at": "09:00"})
    assert r.status_code == 422 and r.json()["errors"] == {"ends_at": "groups.error.time_order"}
    # No start: the end is not made up.
    r = admin_client.post(url, json={"weekday": 5, "starts_at": ""})
    assert r.status_code == 422 and "starts_at" in r.json()["errors"]


def test_the_slot_form_prefills_the_end(admin_client: TestClient, db: Session) -> None:
    g = _group(admin_client, club(admin_client, "Північ"))
    page = f"/schedule/groups/{g['id']}"
    html = admin_client.get(page).text
    form = re.search(r"<form[^>]*data-slot-form[^>]*>", html, re.S)
    assert form is not None
    assert 'data-default-length="90"' in form.group(0) and "length: 90" in form.group(0)
    start = re.search(r'<input[^>]*id="s-start"[^>]*>', html)
    end = re.search(r'<input[^>]*id="s-end"[^>]*>', html)
    assert start is not None and end is not None
    assert '@change="prefill($event.target.value)"' in start.group(0)
    # The end may stay empty: the server takes the usual length then.
    assert 'x-ref="end"' in end.group(0) and "required" not in end.group(0)
    assert "Типово через 90 хв після початку" in html

    token = page_csrf(admin_client, page)
    r = admin_client.post(
        f"{page}/slots",
        data={"csrf_token": token, "weekday": str(WEEKDAY), "starts_at": "17:15", "ends_at": ""},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    db.expire_all()
    slot = db.scalars(select(TrainingSlot).where(TrainingSlot.group_id == g["id"])).one()
    assert (slot.starts_at, slot.ends_at) == ("17:15", "18:45")
    # A refused form keeps the end the coach typed, and the end no longer follows it.
    wrong = admin_client.post(
        f"{page}/slots",
        data={"csrf_token": token, "weekday": "1", "starts_at": "21:00", "ends_at": "20:30"},
    )
    assert wrong.status_code == 422 and "follow: false" in wrong.text
