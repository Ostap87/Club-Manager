"""Changes of one training (A1): cancelled, moved, a substitute. What they do to the
schedule, the coach's day, the attendance sheet, a QR scan, the memberships and the
cabinets; the notice (only when confirmed, once); the rights, the log, the migrations.
The people and clubs are invented; nothing leaves the test."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from alembic import command
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core import clock, migrate, options, timezones
from app.core.context import Actor, ClubContext
from app.core.events.bus import bus
from app.core.models import AuditLog, Club, Role, User
from app.core.options import ClubOptions
from app.modules.athletes.models import Athlete
from app.modules.attendance.models import AttendanceMark, AttendanceSession
from app.modules.groups.models import (
    TrainingGroupMember,
    TrainingSessionChange,
    TrainingSlot,
)
from app.modules.groups.service import coach_trainings
from app.modules.groups.sessions import SessionChanged, SessionNoticeSent, closed_by, expand
from app.modules.notifications import delivery
from app.modules.notifications.models import Delivery, NotificationPref
from tests.api.conftest_b import athlete, club, disable_module, set_level
from tests.api.test_attendance_qr import Hall, _at, _marks, _scan
from tests.api.test_cabinet_reminders import (
    _choose,
    _family,
    _link_telegram,
    _mine,
    _now,
    _settings,
)
from tests.api.test_groups import MONDAY, TODAY, _group, _members, _slot, _week
from tests.api.test_membership_sessions import _membership, _numbers, _plan
from tests.conftest import ADMIN_PASSWORD, Seed, add_user, make_settings, page_csrf, web_login

TOMORROW = TODAY + timedelta(days=1)
YESTERDAY = TODAY - timedelta(days=1)
REASON = "Зал зайнято змаганнями"


def _path(group: str, slot: str, day: date = TODAY) -> str:
    return f"/api/v1/groups/{group}/trainings/{slot}/{day.isoformat()}/change"


def _page(group: str, slot: str, day: date = TODAY) -> str:
    return f"/schedule/groups/{group}/trainings/{slot}/{day.isoformat()}"


def _change(
    client: TestClient, group: str, slot: str, day: date = TODAY, expect: int = 200, **body: Any
) -> dict[str, Any]:
    r = client.put(_path(group, slot, day), json=body)
    assert r.status_code == expect, r.text
    return dict(r.json())


def _cancel(client: TestClient, group: str, slot: str, day: date = TODAY) -> dict[str, Any]:
    return _change(client, group, slot, day, kind="cancelled", reason=REASON)


def _errors(body: dict[str, Any]) -> str:
    return json.dumps(body, ensure_ascii=False)


def _slot_id(client: TestClient, group: str) -> str:
    return str(client.get(f"/api/v1/groups/{group}").json()["slots"][0]["id"])


def _mark(
    client: TestClient, group: str, athlete_id: str, day: date, start: str = "18:00"
) -> tuple[int, str]:
    r = client.post(
        "/api/v1/attendance/sessions",
        json={
            "held_on": day.isoformat(),
            "start_time": start or None,
            "source": f"group:{group}",
            "marks": [{"athlete_id": athlete_id, "status": "present"}],
        },
    )
    return r.status_code, r.text


def _post(client: TestClient, url: str, page: str, **data: str) -> Any:
    return client.post(
        url, data={**data, "csrf_token": page_csrf(client, page)}, follow_redirects=False
    )


# ---- the schedule by date ------------------------------------------------------------------


def _change_row(slot: TrainingSlot, day: date, kind: str, **kw: Any) -> TrainingSessionChange:
    return TrainingSessionChange(
        id=f"c{day}", slot_id=slot.id, group_id="g", held_on=day, kind=kind, **kw
    )


def test_expand_applies_the_changes_and_nothing_else() -> None:
    slot = TrainingSlot(
        id="s",
        group_id="g",
        weekday=1,
        starts_at="18:00",
        ends_at="19:30",
        place="A",
        started_on=date(2026, 1, 1),
    )
    first = date(2026, 3, 2)  # a Monday
    weeks = [first + timedelta(days=7 * i) for i in range(4)]
    changes = [
        _change_row(slot, weeks[0], "cancelled", reason="x"),
        _change_row(
            slot,
            weeks[1],
            "moved",
            new_date=weeks[1] + timedelta(days=2),
            new_starts_at="10:00",
            new_ends_at="11:00",
        ),
        _change_row(
            slot,
            weeks[2],
            "moved",
            new_date=weeks[2],
            new_starts_at="20:00",
            new_ends_at="21:00",
            new_place="B",
        ),
        _change_row(slot, weeks[3], "substitute", substitute_user_id="u"),
    ]
    got = expand([slot], changes, first, weeks[3])
    assert [(o.day, o.starts_at, o.place, o.state, o.struck, o.substitute_id) for o in got] == [
        (weeks[0], "18:00", "A", "cancelled", True, None),
        (weeks[1], "18:00", "A", "moved_away", True, None),
        (weeks[1] + timedelta(days=2), "10:00", None, "moved_here", False, None),
        (weeks[2], "20:00", "B", "moved", False, None),
        (weeks[3], "18:00", "A", "substitute", False, "u"),
    ]
    # What cannot be marked: the cancelled one, both moved ones at their old hour, and a
    # sheet without the hour when nothing else takes place that day.
    assert closed_by(got, weeks[0], "18:00") is got[0]
    assert closed_by(got, weeks[0], "") is got[0]
    assert closed_by(got, weeks[1], "18:00") is got[1]
    assert closed_by(got, weeks[1] + timedelta(days=2), "10:00") is None
    assert closed_by(got, weeks[2], "18:00") is got[3]
    assert closed_by(got, weeks[2], "20:00") is None
    assert closed_by(got, weeks[3], "18:00") is None
    # The slot was taken off the schedule before the day of the move: no training.
    slot.ended_on = weeks[0]
    assert [o.day for o in expand([slot], changes, weeks[1], weeks[3])] == []


# ---- cancelled -----------------------------------------------------------------------------


def test_a_cancelled_training_is_crossed_out_everywhere_and_never_marked(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    hall = Hall(admin_client)
    group, slot = hall.group["id"], _slot_id(admin_client, hall.group["id"])
    membership = _membership(admin_client, hall.athlete, _plan(admin_client, sessions=8))
    _at(monkeypatch, "18:02")
    _cancel(admin_client, group, slot)

    # The weekly schedule itself is untouched.
    assert len(admin_client.get(f"/api/v1/groups/{group}").json()["slots"]) == 1
    cell = next(c for c in _week(admin_client) if c["date"] == TODAY.isoformat())
    assert (cell["state"], cell["change"]["reason"], cell["session_id"]) == (
        "cancelled",
        REASON,
        None,
    )
    html = admin_client.get("/schedule").text
    assert "<s>18:00–19:30</s>" in html and REASON in html and "data-mark>" not in html
    html = admin_client.get(f"/schedule/groups/{group}").text
    assert 'data-state="cancelled"' in html and REASON in html
    html = admin_client.get("/").text
    assert "data-fact-off" in html and f"скасовано: {REASON}" in html
    html = admin_client.get("/attendance").text
    assert 'data-training-closed="cancelled"' in html and REASON in html
    assert "data-training>" not in html

    # The sheet says why, has nothing to save, and a mark is refused whatever is sent.
    sheet = admin_client.get(
        f"/attendance?source=group:{group}&date={TODAY.isoformat()}&time=18:00"
    ).text
    assert "data-sheet-closed" in sheet and REASON in sheet and "data-save-bar" not in sheet
    assert "data-row" not in sheet.split("data-sheet-closed")[1] and "data-sheet-count" not in sheet
    for start in ("18:00", "", "17:00"):
        status, text = _mark(admin_client, group, hall.athlete, TODAY, start)
        assert status == 422 and "attendance.error.cancelled" in text, (start, text)

    # The QR code does not work for it; the public screen does not tell the reason.
    told = _scan(app, hall.device, hall.code)
    assert told["result"] == "cancelled" and told["message"] == "Це тренування скасовано"
    assert REASON not in json.dumps(told, ensure_ascii=False)
    assert _marks(db, hall.athlete) == []
    assert _numbers(admin_client, membership["id"])[2] == 8

    # Called off: everything is back, and the scan marks it and counts it.
    r = admin_client.post(_path(group, slot) + "/withdraw")
    assert r.status_code == 200 and r.json()["withdrawn"] is True
    assert admin_client.get(_path(group, slot)).status_code == 404
    assert _scan(app, hall.device, hall.code)["result"] == "marked"
    assert _numbers(admin_client, membership["id"])[2] == 7


def test_a_marked_training_is_not_cancelled_and_a_deleted_sheet_does_not_come_back(
    admin_client: TestClient, db: Session
) -> None:
    member_club = club(admin_client, "Оболонь")
    kid = athlete(admin_client, "Тестовий", member_club)
    group = _group(admin_client, member_club)["id"]
    slot = _slot(admin_client, group)["id"]
    _members(admin_client, group, kid)
    assert _mark(admin_client, group, kid, TODAY)[0] in (200, 201)
    body = _change(admin_client, group, slot, expect=422, kind="cancelled", reason=REASON)
    assert "groups.error.change_marked" in _errors(body)
    moved = _change(admin_client, group, slot, expect=422, kind="moved", new_starts_at="20:00")
    assert "groups.error.change_marked" in _errors(moved)
    # A substitute changes nothing about the marks.
    session = db.scalars(select(AttendanceSession)).one()
    assert admin_client.delete(f"/api/v1/attendance/sessions/{session.id}").status_code == 204
    _cancel(admin_client, group, slot)
    r = admin_client.post(f"/api/v1/attendance/sessions/{session.id}/restore")
    db.expire_all()
    again = db.get(AttendanceSession, session.id)
    assert r.status_code == 422 and "attendance.error.cancelled" in r.text
    assert again is not None and again.deleted_at is not None


# ---- moved ---------------------------------------------------------------------------------


def test_a_training_moved_to_another_date_is_marked_and_counted_on_the_new_date(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    hall = Hall(admin_client)
    group, slot = hall.group["id"], _slot_id(admin_client, hall.group["id"])
    membership = _membership(admin_client, hall.athlete, _plan(admin_client, sessions=8))
    change = _change(
        admin_client,
        group,
        slot,
        kind="moved",
        new_date=TOMORROW.isoformat(),
        new_starts_at="10:00",
        new_place="Малий зал",
    )
    # Without an end the training keeps its length.
    assert (change["new_ends_at"], change["new_place"]) == ("11:30", "Малий зал")

    _at(monkeypatch, "18:02")
    told = _scan(app, hall.device, hall.code)
    assert told["result"] == "moved"
    assert told["message"] == f"Тренування перенесено на {TOMORROW:%d.%m.%Y}, 10:00"
    status, text = _mark(admin_client, group, hall.athlete, TODAY)
    assert status == 422 and "attendance.error.training_moved" in text
    assert _marks(db, hall.athlete) == []

    _at(monkeypatch, "10:05", day_shift=1)
    html = admin_client.get("/attendance").text
    assert f"date={TOMORROW.isoformat()}" in html and "Малий зал" in html
    assert _scan(app, hall.device, hall.code)["result"] == "marked"
    session = db.scalars(select(AttendanceSession)).one()
    assert (session.held_on, session.start_time) == (TOMORROW, time(10, 0))
    assert _numbers(admin_client, membership["id"])[2] == 7
    # Marked on its new date: moving it again or calling the move off is refused.
    r = admin_client.post(_path(group, slot) + "/withdraw")
    assert r.status_code == 422 and "groups.error.change_marked" in r.text


def test_a_training_moved_within_the_day(
    app: FastAPI, admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    hall = Hall(admin_client)
    group, slot = hall.group["id"], _slot_id(admin_client, hall.group["id"])
    _change(admin_client, group, slot, kind="moved", new_starts_at="21:00", new_ends_at="22:00")
    _at(monkeypatch, "18:02")
    assert _scan(app, hall.device, hall.code)["result"] == "moved"
    assert _mark(admin_client, group, hall.athlete, TODAY)[0] == 422
    _at(monkeypatch, "21:02")
    assert _scan(app, hall.device, hall.code)["result"] == "marked"
    # Only the place: the same hour, still markable.
    other = _group(admin_client, hall.club, "Інша")["id"]
    slot = _slot(admin_client, other, start="12:00", end="13:00", place="A")["id"]
    _change(admin_client, other, slot, kind="moved", new_place="B")
    _members(admin_client, other, hall.athlete)
    assert _mark(admin_client, other, hall.athlete, TODAY, "12:00")[0] in (200, 201)


def test_what_a_move_refuses(admin_client: TestClient) -> None:
    member_club = club(admin_client, "Оболонь")
    group = _group(admin_client, member_club)["id"]
    slot = _slot(admin_client, group)["id"]
    _slot(admin_client, group, weekday=TOMORROW.isoweekday(), start="10:00", end="11:00")

    def refused(key: str, day: date = TODAY, **body: Any) -> None:
        got = _change(admin_client, group, slot, day, expect=422, **body)
        assert key in _errors(got), got

    refused("groups.error.reason", kind="cancelled")
    refused("groups.error.reason_long", kind="cancelled", reason="x" * 301)
    refused("groups.error.change_nothing", kind="moved")
    refused("groups.error.new_date_past", kind="moved", new_date=YESTERDAY.isoformat())
    refused("groups.error.time", kind="moved", new_starts_at="25:00")
    refused("groups.error.time_order", kind="moved", new_starts_at="20:00", new_ends_at="19:00")
    refused("groups.error.place_long", kind="moved", new_place="x" * 121)
    refused(
        "groups.error.change_time_taken",
        kind="moved",
        new_date=TOMORROW.isoformat(),
        new_starts_at="10:00",
    )
    assert admin_client.put(_path(group, slot), json={"kind": "later"}).status_code == 422
    # The slot has no training on another weekday, and no page or API for one.
    assert admin_client.get(_page(group, slot, TOMORROW)).status_code == 404
    r = admin_client.put(_path(group, slot, TOMORROW), json={"kind": "cancelled", "reason": "x"})
    assert r.status_code == 404
    # A weekly training is not added on top of one that was moved to that hour.
    _change(
        admin_client,
        group,
        slot,
        kind="moved",
        new_date=TOMORROW.isoformat(),
        new_starts_at="15:00",
    )
    _slot(
        admin_client,
        group,
        weekday=TOMORROW.isoweekday(),
        start="15:00",
        end="16:00",
        expect=422,
    )


# ---- a substitute --------------------------------------------------------------------------


def _coach_ctx(seed: Seed) -> ClubContext:
    return ClubContext(
        club_id=seed.club.id, actor=Actor(seed.coach.id, "Coach", seed.club.id, Role.COACH)
    )


def test_the_substitute_has_the_training_today_and_the_coach_does_not(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    member_club = club(admin_client, "Оболонь", [seed.coach.id])
    taken = _group(admin_client, member_club, "Чужа група")["id"]
    own = _group(admin_client, member_club, "Своя група", coach_user_id=seed.coach.id)["id"]
    slot = _slot(admin_client, taken)["id"]
    own_slot = _slot(admin_client, own, start="09:00", end="10:00")["id"]
    assert coach_trainings(db, _coach_ctx(seed), TODAY) == []  # no right to the schedule
    assert set_level(admin_client, seed, "training.group", "read") == 204
    names = [c.group.name for c in coach_trainings(db, _coach_ctx(seed), TODAY)]
    assert names == ["Своя група"]

    _change(admin_client, taken, slot, kind="substitute", substitute_user_id=seed.coach.id)
    cells = coach_trainings(db, _coach_ctx(seed), TODAY)
    assert [(c.group.name, c.starts_at) for c in cells] == [
        ("Своя група", "09:00"),
        ("Чужа група", "18:00"),
    ]
    html = coach_client.get("/").text
    assert "09:00 Своя група" in html and "18:00 Чужа група" in html
    mine = coach_client.get("/api/v1/schedule", params={"mine": "true"}).json()
    assert {c["group_name"] for c in mine if c["date"] == TODAY.isoformat()} == {
        "Своя група",
        "Чужа група",
    }
    # The replaced coach has no training (the administrator leads "Чужа група").
    admin_ctx = ClubContext(
        club_id=seed.club.id, actor=Actor(seed.admin.id, "Admin", seed.club.id, Role.ADMIN)
    )
    assert coach_trainings(db, admin_ctx, TODAY) == []
    assert len(coach_trainings(db, admin_ctx, TODAY, seed.coach.id)) == 2
    # ... and the other way round: somebody covers for the coach.
    _change(admin_client, own, own_slot, kind="substitute", substitute_user_id=seed.admin.id)
    db.expire_all()
    names = [c.group.name for c in coach_trainings(db, _coach_ctx(seed), TODAY)]
    assert names == ["Чужа група"]
    # The substitute's name is on the schedule.
    assert f"Тренує {seed.coach.display_name}" in admin_client.get("/schedule").text


def test_who_may_substitute(admin_client: TestClient, db: Session, seed: Seed) -> None:
    member_club = club(admin_client, "Оболонь", [seed.coach.id])
    stranger = add_user(db, seed.club, "coach-elsewhere", ADMIN_PASSWORD, Role.COACH)
    db.commit()
    group = _group(admin_client, member_club, coach_user_id=seed.coach.id)["id"]
    slot = _slot(admin_client, group)["id"]
    for user_id, key in (
        (None, "groups.error.substitute"),
        (seed.coach.id, "groups.error.substitute_same"),
        (stranger.id, "groups.error.substitute_unknown"),
        ("nobody", "groups.error.substitute_unknown"),
    ):
        got = _change(
            admin_client, group, slot, expect=422, kind="substitute", substitute_user_id=user_id
        )
        assert key in _errors(got)
    html = admin_client.get(_page(group, slot)).text
    assert stranger.id not in html and seed.admin.id in html


# ---- rights --------------------------------------------------------------------------------


def test_who_may_not_change_a_training(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    mine = club(admin_client, "Оболонь", [seed.coach.id])
    closed = club(admin_client, "Троєщина")
    group = _group(admin_client, mine)["id"]
    slot = _slot(admin_client, group)["id"]
    foreign = _group(admin_client, closed, "Інший клуб")["id"]
    foreign_slot = _slot(admin_client, foreign)["id"]
    body = {"kind": "cancelled", "reason": REASON}

    assert set_level(admin_client, seed, "training.group", "write") == 204
    # A group of a member club the coach does not work with does not exist for the coach.
    assert coach_client.get(_page(foreign, foreign_slot)).status_code == 404
    assert coach_client.put(_path(foreign, foreign_slot), json=body).status_code == 404
    # A slot of another group under this group's address.
    assert admin_client.put(_path(group, foreign_slot), json=body).status_code == 404

    assert set_level(admin_client, seed, "training.group", "read") == 204
    assert coach_client.put(_path(group, slot), json=body).status_code == 403
    assert coach_client.post(_path(group, slot) + "/withdraw").status_code == 403
    assert coach_client.get(_path(group, slot) + "/notice").status_code == 403
    assert coach_client.post(_path(group, slot) + "/notice", json={}).status_code == 403
    page = _page(group, slot)
    html = coach_client.get(page).text
    assert "data-read-only" in html and "data-change-form" not in html
    for url in (page, page + "/withdraw", page + "/notice"):
        assert _post(coach_client, url, "/schedule", **body).status_code == 403
    assert "data-change-link" not in coach_client.get("/schedule").text
    _cancel(admin_client, group, slot)
    # Who reads the schedule sees the change.
    assert coach_client.get(_path(group, slot)).json()["reason"] == REASON
    assert REASON in coach_client.get("/schedule").text

    assert set_level(admin_client, seed, "training.group", "none") == 204
    assert coach_client.get(page).status_code == 403
    assert coach_client.get(_path(group, slot)).status_code == 403
    assert coach_client.get(f"/api/v1/groups/{group}/changes").status_code == 403

    disable_module(admin_client, "groups")
    assert admin_client.get(page).status_code in (403, 404)
    assert admin_client.get(_path(group, slot)).status_code in (403, 404)


def test_another_clubs_administrator_reaches_no_change(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    group = _group(admin_client, club(admin_client, "Оболонь"))["id"]
    slot = _slot(admin_client, group)["id"]
    _cancel(admin_client, group, slot)
    other = Club(name="Other Club", slug="other-club-a1")
    db.add(other)
    db.flush()
    add_user(db, other, "admin-other-a1", ADMIN_PASSWORD, Role.ADMIN)
    db.commit()
    with TestClient(app) as stranger:
        web_login(stranger, "admin-other-a1", ADMIN_PASSWORD)
        for url in (
            _path(group, slot),
            _path(group, slot) + "/notice",
            _page(group, slot),
            f"/api/v1/groups/{group}/changes",
        ):
            assert stranger.get(url).status_code == 404, url


# ---- the page ------------------------------------------------------------------------------


def test_the_page_changes_a_training_and_keeps_what_was_typed(admin_client: TestClient) -> None:
    group = _group(admin_client, club(admin_client, "Оболонь"))["id"]
    slot = _slot(admin_client, group)["id"]
    page = _page(group, slot)
    r = _post(admin_client, page, page, kind="cancelled", reason="")
    assert r.status_code == 422 and "Вкажіть причину" in r.text
    r = _post(admin_client, page, page, kind="cancelled", reason=REASON)
    assert r.status_code == 303 and r.headers["location"] == page + "#notice"
    html = admin_client.get(page).text
    assert 'data-change-now="cancelled"' in html and REASON in html
    # The same page turns it into a move, and takes the change back.
    form = {
        "kind": "moved",
        "new_date": TOMORROW.isoformat(),
        "new_starts_at": "18:00",
        "new_ends_at": "",
        "new_place": "",
        "reason": "",
    }
    assert _post(admin_client, page, page, **form).status_code == 303
    got = admin_client.get(_path(group, slot)).json()
    assert (got["kind"], got["new_date"], got["new_ends_at"], got["version"]) == (
        "moved",
        TOMORROW.isoformat(),
        "19:30",
        2,
    )
    listed = admin_client.get(f"/api/v1/groups/{group}/changes").json()
    assert [c["id"] for c in listed] == [got["id"]]
    assert _post(admin_client, page + "/withdraw", page).status_code == 303
    assert admin_client.get(f"/api/v1/groups/{group}/changes").json() == []


def test_the_log_and_the_event(admin_client: TestClient, db: Session) -> None:
    group = _group(admin_client, club(admin_client, "Оболонь"))["id"]
    slot = _slot(admin_client, group)["id"]
    seen: list[SessionChanged] = []
    bus.subscribe(SessionChanged, seen.append)
    change = _cancel(admin_client, group, slot)
    _cancel(admin_client, group, slot)  # the same again changes nothing and says nothing
    _change(admin_client, group, slot, kind="cancelled", reason="Інша причина")
    admin_client.post(_path(group, slot) + "/withdraw")
    assert [(e.kind, e.held_on, e.withdrawn) for e in seen] == [
        ("cancelled", TODAY, False),
        ("cancelled", TODAY, False),
        ("cancelled", TODAY, True),
    ]
    assert {e.change_id for e in seen} == {change["id"]}
    rows = db.scalars(
        select(AuditLog)
        .where(AuditLog.entity_type == "training_session_change")
        .order_by(AuditLog.created_at, AuditLog.id)
    ).all()
    assert [r.action for r in rows] == ["create", "update", "update"]
    assert rows[1].changes["reason"] == [REASON, "Інша причина"]
    assert "version" not in rows[1].changes
    html = admin_client.get("/admin/audit").text
    assert "Зміна тренування" in html and "training_session_change." not in html


# ---- the notice ----------------------------------------------------------------------------


def _told(db: Session, user: User) -> list[Delivery]:
    return _mine(db, user, kind="my.session_change")


def _address(db: Session, user: User) -> None:
    db.execute(update(User).where(User.id == user.id).values(email="parent@example.com"))
    db.commit()


def _dispatch(db: Session, at: str = "10:05") -> dict[str, int]:
    return dict(delivery.dispatch(db, _settings(), "dev", timezone="Europe/Kyiv", now=_now(at)))


def _team(admin: TestClient, db: Session, *athletes: str) -> tuple[str, str]:
    member_club = club(admin, "Південь")
    db.execute(update(Athlete).where(Athlete.id.in_(athletes)).values(member_club_id=member_club))
    db.commit()
    group = _group(admin, member_club, "Діти вечір")["id"]
    slot = _slot(admin, group)["id"]
    _members(admin, group, *athletes)
    return group, slot


def test_the_group_is_told_once_and_only_when_somebody_confirms(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    parent, first, _second, user = _family(app, admin_client, db)
    group, slot = _team(admin_client, db, first)
    _address(db, user)
    _choose(parent, "in_app", "email")
    sent: list[SessionNoticeSent] = []
    bus.subscribe(SessionNoticeSent, sent.append)
    change = _cancel(admin_client, group, slot)
    # Saving a change sends nothing.
    assert sent == [] and _told(db, user) == []

    draft = admin_client.get(_path(group, slot) + "/notice").json()
    assert draft["can_send"] and not draft["sent"]
    assert (draft["accounts"], draft["telegram"], draft["email"]) == (1, 0, 1)
    assert "скасовано" in draft["text"] and REASON in draft["text"]
    page = _page(group, slot)
    assert "data-notice-send" in admin_client.get(page).text

    text = "Сьогодні не тренуємось.\nПобачимось у п'ятницю."
    r = _post(admin_client, page + "/notice", page, notice_text=text, version="1")
    assert r.status_code == 303
    rows = _told(db, user)
    assert sorted(d.channel for d in rows) == ["email", "in_app"]
    assert all(d.link == f"/my/training?a={first}#change-{change['id']}" for d in rows)
    assert all("Побачимось у п'ятницю." in (d.body or "") for d in rows)
    # A second press, by the page or by the API, sends nothing more.
    r = _post(admin_client, page + "/notice", page, notice_text=text, version="1")
    assert r.status_code == 303 and len(_told(db, user)) == 2 and len(sent) == 1
    r = admin_client.post(_path(group, slot) + "/notice", json={})
    assert r.status_code == 422 and "groups.error.notice_sent" in r.text
    html = admin_client.get(page).text
    assert "data-notice-sent" in html and "data-notice-send>" not in html

    # The log: one entry about the notice and one per athlete.
    logged = db.scalars(select(AuditLog).where(AuditLog.action == "session_notice")).all()
    assert sorted((r.entity_type, r.entity_id) for r in logged) == sorted(
        [("training_session_change", change["id"]), ("athlete", first)]
    )
    whole = next(r for r in logged if r.entity_type == "training_session_change")
    assert whole.changes["accounts"] == [None, 1] and whole.changes["notice_text"][1] == text
    # The cabinet shows it, crossed out, where the notice leads.
    html = parent.get(f"/my/training?a={first}").text
    assert f'id="change-{change["id"]}"' in html and REASON in html and "<s" in html


def test_an_edited_change_may_be_told_again_and_a_stale_notice_is_not_sent(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    parent, first, _second, user = _family(app, admin_client, db)
    group, slot = _team(admin_client, db, first)
    _address(db, user)
    _choose(parent, "in_app", "email")
    _cancel(admin_client, group, slot)
    notice = _path(group, slot) + "/notice"
    assert admin_client.post(notice, json={}).status_code == 200
    _change(
        admin_client,
        group,
        slot,
        kind="moved",
        new_date=TOMORROW.isoformat(),
        new_starts_at="10:00",
    )
    # The sender read the text about the cancelled training: refused.
    r = admin_client.post(notice, json={"version": 1})
    assert r.status_code == 422 and "groups.error.notice_stale" in r.text
    # What was queued about the first version is not sent any more.
    _dispatch(db)
    assert {d.status for d in _told(db, user)} == {"cancelled"}
    r = admin_client.post(notice, json={"version": 2})
    assert r.status_code == 200 and "10:00" in r.json()["text"]
    assert len(_told(db, user)) == 4
    # Withdrawn after the group was told: it can be told that the training is on.
    admin_client.post(_path(group, slot) + "/withdraw")
    draft = admin_client.get(notice).json()
    assert draft["can_send"] and "за розкладом" in draft["text"]
    assert "Групу сповістили про зміну" in admin_client.get(_page(group, slot)).text
    assert admin_client.post(notice, json={}).status_code == 200
    assert len(_told(db, user)) == 6
    _dispatch(db)
    assert sorted(d.status for d in _told(db, user)).count("cancelled") == 4


def test_a_withdrawn_change_nobody_heard_of_needs_no_notice(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    _parent, first, _second, _user = _family(app, admin_client, db)
    group, slot = _team(admin_client, db, first)
    _cancel(admin_client, group, slot)
    admin_client.post(_path(group, slot) + "/withdraw")
    assert admin_client.get(_path(group, slot) + "/notice").status_code == 404
    assert 'id="notice"' not in admin_client.get(_page(group, slot)).text


def test_the_notice_text_and_who_hears_it(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    parent, first, _second, user = _family(app, admin_client, db)
    group, slot = _team(admin_client, db, first)
    _cancel(admin_client, group, slot)
    notice, page = _path(group, slot) + "/notice", _page(group, slot)
    r = _post(admin_client, page + "/notice", page, notice_text="  ", version="1")
    assert r.status_code == 422 and "Напишіть текст" in r.text
    r = admin_client.post(notice, json={"text": "x" * 1001})
    assert r.status_code == 422 and "groups.error.notice_long" in r.text
    # Telegram linked: the saved choice includes the new kind.
    _link_telegram(db, parent, 4242)
    _choose(parent, "in_app", "telegram")
    assert admin_client.get(notice).json()["telegram"] == 1
    # The person switched this kind off: nobody is left to tell.
    settings = parent.get("/api/v1/my/notifications/settings").json()
    kinds = [k for k in settings["kinds"] if k != "session_change"]
    assert len(kinds) < len(settings["kinds"])
    _choose(parent, "in_app", kinds=kinds)
    draft = admin_client.get(notice).json()
    assert not draft["can_send"] and draft["accounts"] == 0
    r = admin_client.post(notice, json={})
    assert r.status_code == 422 and "groups.error.notice_nobody" in r.text
    assert "data-notice-nobody" in admin_client.get(page).text
    # With notifications off nothing can be sent, and the change itself works on.
    disable_module(admin_client, "notifications")
    assert "data-notice-off" in admin_client.get(page).text
    assert _told(db, user) == []


# ---- the club's clock ----------------------------------------------------------------------


@pytest.mark.parametrize("zone_name", ["Pacific/Kiritimati", "Pacific/Pago_Pago"])
def test_the_day_of_a_change_is_the_clubs_own(
    zone_name: str,
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The club is a day ahead of (or behind) the server's date: the cancelled training
    is the one of the club's own day."""
    hall = Hall(admin_client)
    group, slot = hall.group["id"], _slot_id(admin_client, hall.group["id"])
    zone = ZoneInfo(zone_name)
    admin = Actor(seed.admin.id, "Admin", seed.club.id, Role.ADMIN)
    ClubOptions(db, seed.club.id).set(options.TIMEZONE, zone_name, admin)
    db.commit()
    try:
        hour = 1 if zone_name == "Pacific/Kiritimati" else 23
        local = datetime.combine(TODAY, time(hour, 5), zone)
        moment = local.astimezone(UTC)
        assert moment.date() != TODAY
        assert moment.astimezone(timezones.installation_zone()).date() != TODAY
        monkeypatch.setattr(clock, "_utcnow", lambda: moment)
        _cancel(admin_client, group, slot)
        html = admin_client.get("/").text
        assert "data-fact-off" in html
        assert 'data-training-closed="cancelled"' in admin_client.get("/attendance").text
        # Tomorrow and yesterday are the club's too.
        r = admin_client.put(
            _path(group, slot), json={"kind": "moved", "new_date": YESTERDAY.isoformat()}
        )
        assert r.status_code == 422 and "new_date_past" in r.text
        local = datetime.combine(TODAY, time(18, 5), zone)
        monkeypatch.setattr(clock, "_utcnow", lambda: local.astimezone(UTC))
        assert _scan(app, hall.device, hall.code)["result"] == "cancelled"
    finally:
        options.reset_cache()


# ---- migrations ----------------------------------------------------------------------------


def test_the_migrations_go_up_and_down(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    cfg = migrate.alembic_config(settings)
    command.upgrade(cfg, "heads")
    path = tmp_path / "club.db"
    db_file = path if path.exists() else next(tmp_path.rglob("*.db"))

    def tables() -> set[str]:
        with sqlite3.connect(db_file) as con:
            return {r[0] for r in con.execute("select name from sqlite_master")}

    assert {"training_session_change", "ux_training_session_change_live"} <= tables()
    command.downgrade(cfg, "groups_0004")
    assert "training_session_change" not in tables()
    command.upgrade(cfg, "heads")
    assert "training_session_change" in tables()


def test_a_saved_choice_of_kinds_gets_the_new_one(db: Session, seed: Seed) -> None:
    """The step of notifications_0006 on rows of every kind."""
    import importlib.util

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from app.modules import notifications

    file = Path(notifications.__file__).parent / "migrations/notifications_0006_session_change.py"
    spec = importlib.util.spec_from_file_location("n6", file)
    assert spec is not None and spec.loader is not None
    step = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(step)
    before = {
        seed.admin.id: ["club_reply", "announcement"],
        seed.coach.id: ["membership_expiring"],
    }
    for user_id, kinds in before.items():
        db.add(NotificationPref(club_id=seed.club.id, user_id=user_id, kinds=kinds, channels=[]))
    db.commit()

    def now() -> dict[str, list[str]]:
        db.expire_all()
        return {p.user_id: p.kinds for p in db.scalars(select(NotificationPref))}

    with Operations.context(MigrationContext.configure(db.connection())):
        step.upgrade()
        assert now() == {
            seed.admin.id: ["club_reply", "announcement", "session_change"],
            seed.coach.id: ["membership_expiring"],
        }
        step.downgrade()
        assert now() == before


def test_marks_of_other_days_are_untouched(admin_client: TestClient, db: Session) -> None:
    """A change of one date leaves the other weeks of the same slot alone."""
    member_club = club(admin_client, "Оболонь")
    kid = athlete(admin_client, "Тестовий", member_club)
    group = _group(admin_client, member_club)["id"]
    slot = _slot(admin_client, group)["id"]
    _members(admin_client, group, kid)
    _cancel(admin_client, group, slot, TODAY + timedelta(days=7))
    assert _mark(admin_client, group, kid, TODAY)[0] in (200, 201)
    assert len(db.scalars(select(AttendanceMark)).all()) == 1
    states = {c["date"]: c["state"] for c in _week(admin_client, week=MONDAY.isoformat())}
    assert states[TODAY.isoformat()] == "planned"


def test_a_cancelled_training_does_not_come_back_to_an_hour_that_is_taken(
    admin_client: TestClient,
) -> None:
    group = _group(admin_client, club(admin_client, "Оболонь"))["id"]
    first = _slot(admin_client, group)["id"]
    second = _slot(admin_client, group, start="10:00", end="11:00")["id"]
    _cancel(admin_client, group, first)
    _change(admin_client, group, second, kind="moved", new_starts_at="18:00")
    r = admin_client.post(_path(group, first) + "/withdraw")
    assert r.status_code == 422 and "groups.error.change_time_taken" in r.text


def test_a_substitute_who_became_the_coach_keeps_the_training(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    member_club = club(admin_client, "Оболонь", [seed.coach.id])
    group = _group(admin_client, member_club)["id"]
    slot = _slot(admin_client, group)["id"]
    body = {"kind": "substitute", "substitute_user_id": seed.coach.id}
    _change(admin_client, group, slot, **body)
    r = admin_client.patch(f"/api/v1/groups/{group}", json={"coach_user_id": seed.coach.id})
    assert r.status_code == 200, r.text
    assert set_level(admin_client, seed, "training.group", "read") == 204
    db.expire_all()
    assert len(coach_trainings(db, _coach_ctx(seed), TODAY)) == 1
    # ... and the change can still be corrected.
    assert _change(admin_client, group, slot, reason="Відпустка", **body)["version"] == 2


def test_a_silent_second_change_does_not_hide_what_the_group_was_told(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    _parent, first, _second, _user = _family(app, admin_client, db)
    group, slot = _team(admin_client, db, first)
    path = _path(group, slot)
    _cancel(admin_client, group, slot)
    assert admin_client.post(path + "/notice", json={}).status_code == 200
    admin_client.post(path + "/withdraw")
    _change(admin_client, group, slot, kind="moved", new_starts_at="20:00")
    admin_client.post(path + "/withdraw")
    draft = admin_client.get(path + "/notice").json()
    assert draft["can_send"] and "за розкладом" in draft["text"]
    assert admin_client.post(path + "/notice", json={}).status_code == 200
    assert admin_client.get(path + "/notice").json()["sent"] is True


def test_a_sheet_of_another_hour_also_stops_a_cancellation(admin_client: TestClient) -> None:
    member_club = club(admin_client, "Оболонь")
    kid = athlete(admin_client, "Тестовий", member_club)
    group = _group(admin_client, member_club)["id"]
    slot = _slot(admin_client, group)["id"]
    _members(admin_client, group, kid)
    assert _mark(admin_client, group, kid, TODAY, "17:00")[0] in (200, 201)
    got = _change(admin_client, group, slot, expect=422, kind="cancelled", reason=REASON)
    assert "groups.error.change_marked" in _errors(got)


def test_a_move_can_be_corrected_after_its_new_date(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    group = _group(admin_client, club(admin_client, "Оболонь"))["id"]
    slot = _slot(admin_client, group)["id"]
    day = TODAY + timedelta(days=7)
    body = {"kind": "moved", "new_date": TOMORROW.isoformat(), "new_starts_at": "10:00"}
    _change(admin_client, group, slot, day, **body)
    _at(monkeypatch, "12:00", day_shift=2)
    assert _change(admin_client, group, slot, day, reason="Ремонт", **body)["version"] == 2
    body["new_date"] = TODAY.isoformat()
    got = _change(admin_client, group, slot, day, expect=422, **body)
    assert "groups.error.new_date_past" in _errors(got)


def test_a_proposal_for_a_training_cancelled_meanwhile_is_not_applied(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    member_club = club(admin_client, "Оболонь", [seed.coach.id])
    kid = athlete(admin_client, "Тестовий", member_club)
    group = _group(admin_client, member_club, coach_user_id=seed.coach.id)["id"]
    day = TODAY - timedelta(days=7)
    since = (day - timedelta(days=7)).isoformat()
    slot = _slot(admin_client, group, started_on=since)["id"]
    _members(admin_client, group, kid)
    db.execute(update(TrainingGroupMember).values(joined_on=day - timedelta(days=7)))
    db.commit()
    set_level(admin_client, seed, "attendance", "propose")
    set_level(admin_client, seed, "training.group", "read")
    status, text = _mark(coach_client, group, kid, day)
    assert status == 202, text
    _cancel(admin_client, group, slot, day)
    change_id = json.loads(text)["change_id"]
    r = admin_client.post(f"/api/v1/changes/{change_id}/approve", json={"note": ""})
    assert r.status_code == 422 and "attendance.error.cancelled" in r.text, r.text
    assert db.scalars(select(AttendanceSession)).all() == []


def test_a_hidden_super_administrator_is_not_offered_and_not_named_as_the_sender(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The administrator of the tests is the super-administrator; "deputy" is not."""
    _parent, first, _second, _user = _family(app, admin_client, db)
    group, slot = _team(admin_client, db, first)
    r = admin_client.patch(f"/api/v1/groups/{group}", json={"coach_user_id": seed.coach.id})
    assert r.status_code == 200, r.text
    seed.admin.display_name = "Прихований Власник"
    add_user(db, seed.club, "deputy-a1", ADMIN_PASSWORD, Role.ADMIN)
    db.commit()
    page = _page(group, slot)
    assert seed.admin.id in admin_client.get(page).text
    with TestClient(app) as deputy:
        web_login(deputy, "deputy-a1", ADMIN_PASSWORD)
        assert "Прихований Власник" not in deputy.get(page).text
        me = {"X-CSRF-Token": page_csrf(deputy, page)}
        body = {"kind": "substitute", "substitute_user_id": seed.admin.id}
        r = deputy.put(_path(group, slot), json=body, headers=me)
        assert r.status_code == 422 and "groups.error.substitute_unknown" in r.text
        _cancel(admin_client, group, slot)
        assert admin_client.post(_path(group, slot) + "/notice", json={}).status_code == 200
        html = deputy.get(page).text
        assert "data-notice-sent" in html and "Прихований Власник" not in html


def test_the_cabinet_shows_a_move_and_a_substitute(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    parent, first, _second, _user = _family(app, admin_client, db)
    group, slot = _team(admin_client, db, first)
    _change(
        admin_client,
        group,
        slot,
        kind="moved",
        new_date=TOMORROW.isoformat(),
        new_starts_at="10:00",
        new_place="Малий зал",
    )
    html = parent.get(f"/my/training?a={first}").text
    assert 'data-portal-change="moved"' in html and "10:00–11:30" in html
    assert "Малий зал" in html and "18:00–19:30</s>" in html
    other = _group(admin_client, club(admin_client, "Північ"), coach_user_id=seed.coach.id)["id"]
    slot = _slot(admin_client, other)["id"]
    _members(admin_client, other, first, expect=422)  # an athlete of another member club
    _change(admin_client, other, slot, kind="substitute", substitute_user_id=seed.admin.id)
    assert "Тренує" not in parent.get(f"/my/training?a={first}").text  # not this athlete's group
    _change(admin_client, group, _slot_id(admin_client, group), kind="moved", new_starts_at="20:00")
    assert "20:00–21:30" in parent.get(f"/my/training?a={first}").text
    own_slot = _slot_id(admin_client, group)
    r = admin_client.patch(f"/api/v1/groups/{group}", json={"coach_user_id": seed.coach.id})
    assert r.status_code == 200, r.text
    _change(admin_client, group, own_slot, kind="substitute", substitute_user_id=seed.admin.id)
    html = parent.get(f"/my/training?a={first}").text
    assert 'data-portal-change="substitute"' in html
    assert f"Тренує {seed.admin.display_name}" in html


def test_a_slot_with_changes_ahead_is_not_taken_off_silently(admin_client: TestClient) -> None:
    group = _group(admin_client, club(admin_client, "Оболонь"))["id"]
    slot = _slot(admin_client, group)["id"]
    day = TODAY + timedelta(days=7)
    _cancel(admin_client, group, slot, day)
    url = f"/api/v1/groups/{group}/slots/{slot}"
    r = admin_client.delete(url)
    assert r.status_code == 422 and "groups.error.slot_changed" in r.text
    page = f"/schedule/groups/{group}"
    r = _post(admin_client, f"{page}/slots/{slot}/remove", page)
    assert r.status_code == 303 and "slot_changed" in r.headers["set-cookie"]
    assert admin_client.post(_path(group, slot, day) + "/withdraw").status_code == 200
    assert admin_client.delete(url).status_code == 204


def test_cleared_fields_of_a_move_are_refused(admin_client: TestClient) -> None:
    group = _group(admin_client, club(admin_client, "Оболонь"))["id"]
    slot = _slot(admin_client, group)["id"]
    page = _page(group, slot)
    form = {"kind": "moved", "new_date": "", "new_starts_at": "", "new_place": "Інший зал"}
    r = _post(admin_client, page, page, **form)
    assert r.status_code == 422
    assert "Неправильна дата." in r.text and "Вкажіть час у форматі" in r.text


def test_a_move_does_not_take_over_the_marks_of_an_extra_training(
    admin_client: TestClient,
) -> None:
    member_club = club(admin_client, "Оболонь")
    kid = athlete(admin_client, "Тестовий", member_club)
    group = _group(admin_client, member_club)["id"]
    slot = _slot(admin_client, group)["id"]
    _slot(admin_client, group, start="09:00", end="10:00")
    _members(admin_client, group, kid)
    assert _mark(admin_client, group, kid, TODAY, "15:00")[0] in (200, 201)
    got = _change(admin_client, group, slot, expect=422, kind="moved", new_starts_at="15:00")
    assert "groups.error.change_time_taken" in _errors(got)


def test_the_sender_is_told_about_the_quiet_hours(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent, first, _second, user = _family(app, admin_client, db)
    group, slot = _team(admin_client, db, first)
    _address(db, user)
    _choose(parent, "in_app", "email")
    _cancel(admin_client, group, slot)
    notice, page = _path(group, slot) + "/notice", _page(group, slot)
    _at(monkeypatch, "12:00")
    assert admin_client.get(notice).json()["quiet_until"] is None
    assert "data-notice-quiet" not in admin_client.get(page).text
    _at(monkeypatch, "22:30")
    assert admin_client.get(notice).json()["quiet_until"] == "08:00"
    assert "надійде о 08:00" in admin_client.get(page).text


def test_a_slot_of_a_switched_off_group_can_be_taken_off(admin_client: TestClient) -> None:
    """Its changes cannot be opened, so they must not hold the slot."""
    group = _group(admin_client, club(admin_client, "Оболонь"))["id"]
    slot = _slot(admin_client, group)["id"]
    _cancel(admin_client, group, slot, TODAY + timedelta(days=7))
    r = admin_client.patch(f"/api/v1/groups/{group}", json={"is_active": False})
    assert r.status_code == 200, r.text
    assert admin_client.delete(f"/api/v1/groups/{group}/slots/{slot}").status_code == 204


def test_a_move_onto_a_day_with_a_sheet_without_an_hour_is_refused(
    admin_client: TestClient, db: Session
) -> None:
    """It would count as marked at once, and could not be withdrawn."""
    member_club = club(admin_client, "Оболонь")
    kid = athlete(admin_client, "Тестовий", member_club)
    group = _group(admin_client, member_club)["id"]
    day, yesterday = TODAY - timedelta(days=7), TODAY - timedelta(days=1)
    slot = _slot(admin_client, group, started_on=day.isoformat())["id"]
    _members(admin_client, group, kid)
    db.execute(update(TrainingGroupMember).values(joined_on=day))
    db.commit()
    status, text = _mark(admin_client, group, kid, yesterday, "")
    assert status in (200, 201), text
    body = {"kind": "moved", "new_date": yesterday.isoformat(), "new_starts_at": "10:00"}
    got = _change(admin_client, group, slot, day, expect=422, **body)
    assert "groups.error.change_time_taken" in _errors(got)


def test_the_list_leaves_out_changes_of_a_slot_taken_off(admin_client: TestClient) -> None:
    group = _group(admin_client, club(admin_client, "Оболонь"))["id"]
    slot = _slot(admin_client, group)["id"]
    _cancel(admin_client, group, slot, TODAY + timedelta(days=7))
    url = f"/api/v1/groups/{group}"
    assert len(admin_client.get(f"{url}/changes").json()) == 1
    assert admin_client.patch(url, json={"is_active": False}).status_code == 200
    assert admin_client.delete(f"{url}/slots/{slot}").status_code == 204
    assert admin_client.patch(url, json={"is_active": True}).status_code == 200
    assert admin_client.get(f"{url}/changes").json() == []


def test_a_move_of_a_slot_taken_off_does_not_hold_its_hour(admin_client: TestClient) -> None:
    group = _group(admin_client, club(admin_client, "Оболонь"))["id"]
    slot = _slot(admin_client, group)["id"]
    day = TODAY + timedelta(days=1)
    _change(
        admin_client, group, slot, kind="moved", new_date=day.isoformat(), new_starts_at="15:00"
    )
    url = f"/api/v1/groups/{group}"
    weekly = {"weekday": day.isoweekday(), "starts_at": "15:00"}
    r = admin_client.post(f"{url}/slots", json=weekly)
    assert r.status_code == 422 and "groups.error.slot_taken" in r.text
    assert admin_client.patch(url, json={"is_active": False}).status_code == 200
    assert admin_client.delete(f"{url}/slots/{slot}").status_code == 204
    assert admin_client.patch(url, json={"is_active": True}).status_code == 200
    r = admin_client.post(f"{url}/slots", json=weekly)
    assert r.status_code == 201, r.text


def test_a_sheet_without_an_hour_of_another_training_does_not_stop_a_move(
    admin_client: TestClient, db: Session
) -> None:
    member_club = club(admin_client, "Оболонь")
    kid = athlete(admin_client, "Тестовий", member_club)
    group = _group(admin_client, member_club)["id"]
    day = TODAY - timedelta(days=7)
    slot = _slot(admin_client, group, started_on=day.isoformat())["id"]
    _slot(
        admin_client,
        group,
        weekday=YESTERDAY.isoweekday(),
        starts_at="09:00",
        started_on=day.isoformat(),
    )
    _members(admin_client, group, kid)
    db.execute(update(TrainingGroupMember).values(joined_on=day))
    db.commit()
    status, text = _mark(admin_client, group, kid, YESTERDAY, "")
    assert status in (200, 201), text
    body = {"kind": "moved", "new_date": YESTERDAY.isoformat(), "new_starts_at": "12:00"}
    _change(admin_client, group, slot, day, **body)


def test_a_move_made_before_the_last_day_of_a_slot_still_counts(admin_client: TestClient) -> None:
    """Yesterday's training was moved to tomorrow; the slot is taken off today."""
    group = _group(admin_client, club(admin_client, "Оболонь"))["id"]
    slot = _slot(
        admin_client,
        group,
        weekday=YESTERDAY.isoweekday(),
        started_on=YESTERDAY.isoformat(),
    )["id"]
    body = {"kind": "moved", "new_date": TOMORROW.isoformat(), "new_starts_at": "15:00"}
    _change(admin_client, group, slot, YESTERDAY, **body)
    url = f"/api/v1/groups/{group}"
    assert admin_client.delete(f"{url}/slots/{slot}").status_code == 204
    assert len(admin_client.get(f"{url}/changes").json()) == 1
    weekly = {"weekday": TOMORROW.isoweekday(), "starts_at": "15:00"}
    r = admin_client.post(f"{url}/slots", json=weekly)
    assert r.status_code == 422 and "groups.error.slot_taken" in r.text
