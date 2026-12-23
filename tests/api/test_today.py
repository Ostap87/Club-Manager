"""The coach's page "Today": the trainings of the day, marks a tap at a time, the badges
next to the athletes, the scanner, and which page a coach starts on. Every access rule is
tried from the side it refuses. The people and clubs are invented."""

from __future__ import annotations

import re
import threading
from datetime import date, timedelta
from html import unescape
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import AuditLog, Role
from app.modules.attendance.models import AttendanceMark, AttendanceSession
from tests.api.conftest_b import athlete, club, disable_module, set_level
from tests.api.test_groups import _group, _members, _slot
from tests.api.test_medical import _cert
from tests.api.test_membership_sessions import _membership, _plan
from tests.api.test_ui_config import ui_set
from tests.conftest import COACH_PASSWORD, Seed, add_user, club_day, page_csrf, web_login

TODAY = club_day()
API = "/api/v1/today"
START = "ui:today.start"
FLAG = re.compile(r"data-athlete-flag>(?:<svg.*?</svg>)?([^<]+)</span>", re.DOTALL)


class Gym:
    """The coach's member club with a group that trains today at 18:00: two athletes in
    it. The coach reads the groups and athletes and marks attendance, nothing more."""

    def __init__(self, admin: TestClient, seed: Seed, level: str = "write") -> None:
        for resource in ("athlete.core", "training.group"):
            assert set_level(admin, seed, resource, "read") == 204
        assert set_level(admin, seed, "attendance", level) == 204
        self.club = club(admin, "Оболонь", [seed.coach.id])
        self.a = athlete(admin, "Вигаданий", self.club, first="Іван")
        self.b = athlete(admin, "Приклад", self.club, first="Олена")
        self.group = _group(admin, self.club, "Дорослі вечір", coach_user_id=seed.coach.id)
        _slot(admin, self.group["id"])
        _members(admin, self.group["id"], self.a, self.b)
        self.source = f"group:{self.group['id']}"
        self.key = {"source": self.source, "time": "18:00"}


@pytest.fixture
def gym(admin_client: TestClient, seed: Seed) -> Gym:
    return Gym(admin_client, seed)


def _sheet(client: TestClient, gym: Gym) -> dict[str, Any]:
    r = client.get(f"{API}/training", params=gym.key)
    assert r.status_code == 200, r.text
    return dict(r.json())


def _page(client: TestClient, gym: Gym) -> str:
    r = client.get("/today/training", params=gym.key)
    assert r.status_code == 200, r.text
    return unescape(r.text)


def _flags(client: TestClient, gym: Gym, athlete_id: str) -> list[str]:
    row = next(a for a in _sheet(client, gym)["athletes"] if a["id"] == athlete_id)
    return [f["label"] for f in row["flags"]]


def _mark(client: TestClient, gym: Gym, athlete_id: str, status: str, **over: Any) -> Any:
    body = {**gym.key, "athlete_id": athlete_id, "status": status, **over}
    return client.post(f"{API}/marks", json=body)


def _statuses(db: Session) -> dict[str, str]:
    db.expire_all()
    return {m.athlete_id: m.status for m in db.scalars(select(AttendanceMark))}


# ---- the start page ------------------------------------------------------------------------


def test_a_coach_starts_on_today_and_keeps_the_dashboard(
    coach_client: TestClient, gym: Gym
) -> None:
    r = coach_client.get("/", follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (303, "/today")
    home = coach_client.get("/?home=1", follow_redirects=False)
    assert home.status_code == 200
    # The menu leads to the dashboard itself, not round to "Today" again.
    assert 'href="/?home=1"' in home.text and 'href="/attendance"' in home.text


def test_an_administrator_starts_on_the_dashboard(admin_client: TestClient, gym: Gym) -> None:
    r = admin_client.get("/", follow_redirects=False)
    assert r.status_code == 200
    assert 'href="/?home=1"' not in r.text
    assert admin_client.get("/today").status_code == 200


def test_the_start_page_is_a_setting_with_an_exception_for_a_coach(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, gym: Gym
) -> None:
    ui_set(admin_client, START, False)
    r = coach_client.get("/", follow_redirects=False)
    assert r.status_code == 200 and 'href="/?home=1"' not in r.text
    assert coach_client.get("/today").status_code == 200  # only the start changes
    ui_set(admin_client, START, True, seed.coach.id)
    assert coach_client.get("/", follow_redirects=False).headers["location"] == "/today"
    ui_set(admin_client, START, None, seed.coach.id)
    assert coach_client.get("/", follow_redirects=False).status_code == 200


def test_a_coach_who_cannot_open_today_starts_on_the_dashboard(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, gym: Gym
) -> None:
    set_level(admin_client, seed, "attendance", "none")
    assert coach_client.get("/", follow_redirects=False).status_code == 200
    set_level(admin_client, seed, "attendance", "read")
    assert coach_client.get("/", follow_redirects=False).status_code == 303
    # Without the schedule of the groups the page would always be empty.
    set_level(admin_client, seed, "private_training", "none")
    set_level(admin_client, seed, "training.group", "none")
    assert coach_client.get("/", follow_redirects=False).status_code == 200
    assert "Розклад груп вам недоступний" in coach_client.get("/today").text
    set_level(admin_client, seed, "training.group", "read")
    disable_module(admin_client, "groups", role="coach")
    assert coach_client.get("/", follow_redirects=False).status_code == 200
    body = {"module": "groups", "role": "coach", "enabled": True}
    assert admin_client.put("/api/v1/admin/modules", json=body).status_code == 204
    assert coach_client.get("/", follow_redirects=False).status_code == 303
    ui_set(admin_client, "nav:/today", False)
    assert coach_client.get("/", follow_redirects=False).status_code == 200
    ui_set(admin_client, "nav:/today", True)
    disable_module(admin_client, "today")
    assert coach_client.get("/", follow_redirects=False).status_code == 200


# ---- who may open it -------------------------------------------------------------------------


def test_without_the_right_nothing_opens(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, gym: Gym, db: Session
) -> None:
    set_level(admin_client, seed, "attendance", "none")
    for path in ("/today", "/today/training", "/today/scan", API, f"{API}/training"):
        assert coach_client.get(path, params=gym.key).status_code == 403, path
    assert _mark(coach_client, gym, gym.a, "present").status_code == 403
    for path, extra in (("rest", {"status": "present"}), ("scan", {"code": "x"})):
        r = coach_client.post(f"{API}/{path}", json={**gym.key, **extra})
        assert r.status_code == 403, path
    assert _statuses(db) == {}


def test_reading_only_shows_the_marks_and_changes_nothing(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    gym = Gym(admin_client, seed, "read")
    # A training nobody marked yet is on the day too, though there is no sheet to open.
    assert [t["source"] for t in coach_client.get(API).json()["trainings"]] == [gym.source]
    assert _mark(admin_client, gym, gym.a, "present").status_code == 200
    sheet = _sheet(coach_client, gym)
    assert sheet["can_mark"] is False and sheet["present"] == 1
    html = _page(coach_client, gym)
    assert "Вигаданий" in html
    assert 'action="/today/' not in html and "/today/scan" not in html
    assert _mark(coach_client, gym, gym.b, "present").status_code == 403
    token = page_csrf(coach_client, "/dashboard/customize")
    for path, extra in (("mark", {"athlete_id": gym.b}), ("rest", {})):
        data = {**gym.key, "status": "present", "csrf_token": token, **extra}
        assert coach_client.post(f"/today/{path}", data=data).status_code == 403
    assert coach_client.post(f"{API}/scan", json={**gym.key, "code": "x"}).status_code == 403
    assert coach_client.get("/today/scan", params=gym.key).status_code == 403
    assert _statuses(db) == {gym.a: "present"}


def test_a_training_of_a_foreign_member_club_is_not_found(
    admin_client: TestClient, coach_client: TestClient, gym: Gym, db: Session
) -> None:
    away = club(admin_client, "Чужий")
    stranger = athlete(admin_client, "Сторонній", away)
    group = _group(admin_client, away, "Чужа група")
    _slot(admin_client, group["id"])
    _members(admin_client, group["id"], stranger)
    key = {"source": f"group:{group['id']}", "time": "18:00"}
    assert [t["source"] for t in coach_client.get(API).json()["trainings"]] == [gym.source]
    assert "Чужа група" not in coach_client.get("/today").text
    for path in ("/today/training", "/today/scan", f"{API}/training"):
        assert coach_client.get(path, params=key).status_code == 404, path
    body = {**key, "athlete_id": stranger, "status": "present"}
    assert coach_client.post(f"{API}/marks", json=body).status_code == 404
    # Nor can a stranger be marked through the coach's own training.
    assert _mark(coach_client, gym, stranger, "present").status_code == 422
    assert _statuses(db) == {}


def test_switched_off_or_hidden_it_is_gone(
    admin_client: TestClient, coach_client: TestClient, gym: Gym
) -> None:
    ui_set(admin_client, "nav:/today", False)
    assert coach_client.get("/today").status_code == 404
    assert coach_client.get(API).status_code == 404
    ui_set(admin_client, "nav:/today", True)
    disable_module(admin_client, "today")
    assert coach_client.get("/today").status_code == 404
    assert admin_client.get(API).status_code == 404


def test_the_hidden_attendance_page_does_not_take_today_away(
    admin_client: TestClient, coach_client: TestClient, gym: Gym
) -> None:
    ui_set(admin_client, "nav:/attendance", False)
    assert _mark(coach_client, gym, gym.a, "present").status_code == 200
    training = coach_client.get(API).json()["trainings"][0]
    assert (training["present"], training["total"]) == (1, 2)


# ---- the day ---------------------------------------------------------------------------------


def test_the_day_lists_own_trainings_first(
    admin_client: TestClient, coach_client: TestClient, gym: Gym
) -> None:
    other = _group(admin_client, gym.club, "Ранкова")  # led by the administrator
    _slot(admin_client, other["id"], start="07:00", end="08:00")
    tomorrow = (TODAY + timedelta(days=1)).isoweekday()
    _slot(admin_client, gym.group["id"], weekday=tomorrow, start="20:00", end="21:00")
    day = coach_client.get(API).json()
    assert day["day"] == TODAY.isoformat()
    assert [(t["label"], t["time"], t["own"]) for t in day["trainings"]] == [
        ("Дорослі вечір", "18:00", True),
        ("Ранкова", "07:00", False),
    ]
    html = coach_client.get("/today").text
    assert html.index("Дорослі вечір") < html.index("Ранкова")


def test_the_day_counts_whom_the_training_page_lists(
    admin_client: TestClient, coach_client: TestClient, gym: Gym
) -> None:
    def numbers() -> tuple[int, int]:
        t = coach_client.get(API).json()["trainings"][0]
        sheet = _sheet(coach_client, gym)
        assert (t["present"], t["total"]) == (sheet["present"], len(sheet["athletes"]))
        return t["present"], t["total"]

    for athlete_id in (gym.a, gym.b):
        _mark(coach_client, gym, athlete_id, "present")
    assert numbers() == (2, 2)
    # Out of the group: the mark of today keeps the athlete on the list of today.
    r = admin_client.delete(f"/api/v1/groups/{gym.group['id']}/members/{gym.a}")
    assert r.status_code == 204, r.text
    assert numbers() == (2, 2)
    assert admin_client.delete(f"/api/v1/athletes/{gym.b}").status_code == 204
    assert numbers() == (1, 1)


def test_a_training_page_without_its_query_leads_to_the_day(
    coach_client: TestClient, gym: Gym
) -> None:
    """Where the sign-in page brings back to: it keeps the path only."""
    for path in ("/today/training", "/today/scan"):
        r = coach_client.get(path, follow_redirects=False)
        assert (r.status_code, r.headers["location"]) == (303, "/today"), path


def test_a_day_without_trainings_says_so(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    set_level(admin_client, seed, "attendance", "write")
    html = coach_client.get("/today").text
    assert "data-today-empty" in html
    assert coach_client.get(API).json()["trainings"] == []


# ---- marks -----------------------------------------------------------------------------------


def test_marks_a_tap_at_a_time_make_one_training(
    coach_client: TestClient, gym: Gym, db: Session
) -> None:
    sheet = _sheet(coach_client, gym)
    assert sheet["session_id"] is None and sheet["unmarked"] == 2
    first = _mark(coach_client, gym, gym.a, "present").json()
    assert (first["present"], first["unmarked"]) == (1, 1)
    _mark(coach_client, gym, gym.b, "excused")
    _mark(coach_client, gym, gym.a, "absent")
    assert _statuses(db) == {gym.a: "absent", gym.b: "excused"}
    sessions = db.scalars(select(AttendanceSession)).all()
    assert [(s.source, s.held_on) for s in sessions] == [(gym.source, TODAY)]


def test_a_tap_on_the_page_answers_with_the_row(coach_client: TestClient, gym: Gym) -> None:
    form = {**gym.key, "day": TODAY.isoformat(), "athlete_id": gym.a, "status": "present"}
    r = coach_client.post("/today/mark", data=form, headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert f'id="a-{gym.a}"' in r.text and gym.b not in r.text
    assert 'data-status="present"' in r.text
    # Without JavaScript the same form goes back to the page.
    r = coach_client.post("/today/mark", data=form, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/today/training?")


def test_the_rest_get_one_mark_and_the_marked_keep_theirs(
    coach_client: TestClient, gym: Gym, db: Session
) -> None:
    _mark(coach_client, gym, gym.a, "excused")
    r = coach_client.post(f"{API}/rest", json={**gym.key, "status": "present"})
    assert r.status_code == 200 and r.json()["unmarked"] == 0
    assert _statuses(db) == {gym.a: "excused", gym.b: "present"}


def test_the_change_log_names_everybody_marked_at_once(
    admin_client: TestClient, coach_client: TestClient, gym: Gym
) -> None:
    """ "The rest" is one entry of the training: every athlete by name, the mark in words."""
    coach_client.post(f"{API}/rest", json={**gym.key, "status": "present"})
    sheet = _sheet(coach_client, gym)["session_id"]
    page = admin_client.get(f"/admin/audit?entity_type=attendance_session&entity_id={sheet}").text
    assert "Вигаданий Іван" in page and "Приклад Олена" in page
    assert "Присутній" in page and "marks." not in page


def test_a_page_left_open_overnight_marks_nothing(
    coach_client: TestClient, gym: Gym, db: Session
) -> None:
    yesterday = (TODAY - timedelta(days=1)).isoformat()
    assert _mark(coach_client, gym, gym.a, "present", day=yesterday).status_code == 422
    for day in (yesterday, "nonsense"):
        form = {**gym.key, "day": day, "athlete_id": gym.a, "status": "present"}
        r = coach_client.post("/today/mark", data=form, headers={"HX-Request": "true"})
        assert r.status_code == 204 and "HX-Trigger" in r.headers, day
    assert _statuses(db) == {}


def test_a_wrong_status_or_hour_is_refused(coach_client: TestClient, gym: Gym, db: Session) -> None:
    form = {**gym.key, "athlete_id": gym.a, "status": "late"}
    coach_client.post("/today/mark", data=form, headers={"HX-Request": "true"})
    assert _mark(coach_client, gym, gym.a, "late").status_code == 422
    assert _mark(coach_client, gym, gym.a, "present", time="19:00").status_code == 404
    assert _mark(coach_client, gym, gym.a, "present", source="group:x").status_code == 404
    assert _statuses(db) == {}


def test_two_first_taps_at_once_make_one_training(
    app: FastAPI, coach_client: TestClient, gym: Gym, db: Session
) -> None:
    """The phone sends the second tap before the first is answered."""
    codes: list[int] = []

    def tap(client: TestClient, athlete_id: str) -> None:
        codes.append(_mark(client, gym, athlete_id, "present").status_code)

    with TestClient(app) as second:
        web_login(second, "coach", COACH_PASSWORD)
        taps = [
            threading.Thread(target=tap, args=(coach_client, gym.a)),
            threading.Thread(target=tap, args=(second, gym.b)),
        ]
        for t in taps:
            t.start()
        for t in taps:
            t.join(20)
    assert codes == [200, 200]
    assert _statuses(db) == {gym.a: "present", gym.b: "present"}
    assert len(db.scalars(select(AttendanceSession)).all()) == 1


def test_a_mark_locks_the_member_club_only(
    coach_client: TestClient, gym: Gym, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An entrance device locks the member club and then writes rows that refer to the
    club: a tap that locked the club first would deadlock with it on PostgreSQL."""
    locked: list[str] = []
    real = Session.scalar

    def scalar(self: Session, statement: Any, *args: Any, **kwargs: Any) -> Any:
        if getattr(statement, "_for_update_arg", None) is not None:
            locked.extend(t.name for t in statement.get_final_froms())
        return real(self, statement, *args, **kwargs)

    monkeypatch.setattr(Session, "scalar", scalar)
    assert _mark(coach_client, gym, gym.a, "present").status_code == 200
    assert set(locked) == {"member_club"}


def test_marks_are_in_the_change_log(coach_client: TestClient, gym: Gym, db: Session) -> None:
    _mark(coach_client, gym, gym.a, "present")
    _mark(coach_client, gym, gym.a, "absent")
    db.expire_all()
    rows = db.scalars(
        select(AuditLog).where(AuditLog.entity_type.like("attendance%")).order_by(AuditLog.id)
    ).all()
    assert rows and all(r.actor_id for r in rows)
    assert "absent" in str([r.changes for r in rows])


# ---- what to know about an athlete -------------------------------------------------------------


def test_the_certificate_badge_follows_the_medical_right(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, gym: Gym
) -> None:
    badge = "Немає дійсної довідки"
    _cert(admin_client, gym.b, TODAY + timedelta(days=90))
    assert badge in _flags(admin_client, gym, gym.a)
    assert badge not in _flags(admin_client, gym, gym.b)
    # The coach has no right to certificates: not in the JSON, not in the HTML.
    assert _flags(coach_client, gym, gym.a) == []
    assert badge not in _page(coach_client, gym)
    r = _mark(coach_client, gym, gym.a, "present")
    assert "довідк" not in r.text.lower()
    form = {**gym.key, "athlete_id": gym.a, "status": "present"}
    r = coach_client.post("/today/mark", data=form, headers={"HX-Request": "true"})
    assert "довідк" not in r.text.lower()
    set_level(admin_client, seed, "medical", "read")
    assert _flags(coach_client, gym, gym.a) == [badge]
    assert _flags(coach_client, gym, gym.b) == []
    assert FLAG.findall(_page(coach_client, gym)) == [badge]


def test_an_expired_certificate_is_no_certificate(admin_client: TestClient, gym: Gym) -> None:
    _cert(admin_client, gym.a, TODAY - timedelta(days=1))
    _cert(admin_client, gym.b, TODAY)
    assert "Немає дійсної довідки" in _flags(admin_client, gym, gym.a)
    assert "Немає дійсної довідки" not in _flags(admin_client, gym, gym.b)


def test_the_debt_badge_follows_the_payment_right(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, gym: Gym
) -> None:
    _membership(admin_client, gym.a, _plan(admin_client, sessions=8))
    assert any(f.startswith("Борг 900") for f in _flags(admin_client, gym, gym.a))
    assert not any(f.startswith("Борг") for f in _flags(admin_client, gym, gym.b))
    set_level(admin_client, seed, "membership", "read")  # memberships are not payments
    assert not any("Борг" in f for f in _flags(coach_client, gym, gym.a))
    assert "Борг" not in _page(coach_client, gym)
    set_level(admin_client, seed, "membership.payment", "read")
    assert any(f.startswith("Борг 900") for f in _flags(coach_client, gym, gym.a))
    ui_set(admin_client, "ui:membership.tab.debtors", False)
    assert not any("Борг" in f for f in _flags(coach_client, gym, gym.a))


def test_a_used_up_membership_shows_to_those_who_read_memberships(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, gym: Gym
) -> None:
    _membership(admin_client, gym.a, _plan(admin_client, sessions=1, name="Одне"))
    _mark(admin_client, gym, gym.a, "present")
    assert _flags(coach_client, gym, gym.a) == []
    set_level(admin_client, seed, "membership", "read")
    assert len(_flags(coach_client, gym, gym.a)) == 1
    assert _flags(coach_client, gym, gym.b) == []


def test_a_restriction_shows_to_those_who_read_restrictions(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, gym: Gym
) -> None:
    body = {
        "title": "Розтягнення",
        "level": "no_training",
        "until": (TODAY + timedelta(days=5)).isoformat(),
    }
    r = admin_client.post(f"/api/v1/athletes/{gym.a}/restrictions", json=body)
    assert r.status_code == 201, r.text
    assert _flags(coach_client, gym, gym.a) == []
    set_level(admin_client, seed, "athlete.restriction", "read")
    assert any("не тренується" in f.lower() for f in _flags(coach_client, gym, gym.a))
    # The name of the injury is on no list.
    assert "Розтягнення" not in ">".join(FLAG.findall(_page(coach_client, gym)))


def test_a_birthday_shows_on_the_day(
    admin_client: TestClient, coach_client: TestClient, gym: Gym
) -> None:
    born = date(1996, TODAY.month, TODAY.day)  # a leap year: any day exists in it
    r = admin_client.patch(f"/api/v1/athletes/{gym.a}", json={"birth_date": born.isoformat()})
    assert r.status_code == 200, r.text
    assert _flags(coach_client, gym, gym.a) == ["День народження"]
    assert _flags(coach_client, gym, gym.b) == []


def test_the_new_badges_stay_off_the_attendance_sheet(admin_client: TestClient, gym: Gym) -> None:
    """Of another day: a birthday or a debt of today says nothing about that training."""
    day = (TODAY - timedelta(days=7)).isoformat()
    key = {"club": gym.club, "date": day}
    html = admin_client.get("/attendance", params=key).text
    assert "Вигаданий" in html and "Немає дійсної довідки" not in html


# ---- quick actions -----------------------------------------------------------------------------


def test_the_trial_action_follows_its_right_and_fills_the_form(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, gym: Gym
) -> None:
    assert _sheet(coach_client, gym)["actions"] == []
    set_level(admin_client, seed, "trial", "read")
    assert _sheet(coach_client, gym)["actions"] == []
    set_level(admin_client, seed, "trial", "write")
    (action,) = _sheet(coach_client, gym)["actions"]
    assert action["key"] == "trial" and action["href"] in _page(coach_client, gym)
    form = coach_client.get(action["href"])
    assert form.status_code == 200
    assert re.search(rf'value="{gym.group["id"]}"\s+selected', form.text)
    assert f'value="{TODAY.isoformat()}"' in form.text and 'value="18:00"' in form.text
    disable_module(admin_client, "trials")
    assert _sheet(coach_client, gym)["actions"] == []


# ---- the scanner --------------------------------------------------------------------------------


def _scan(client: TestClient, gym: Gym, code: str, **over: Any) -> dict[str, Any]:
    r = client.post(f"{API}/scan", json={**gym.key, "code": code, **over})
    assert r.status_code == 200, r.text
    return dict(r.json())


def _code(admin: TestClient, athlete_id: str) -> str:
    return str(admin.get(f"/api/v1/attendance/codes/{athlete_id}").json()["code"])


def test_a_card_before_the_coachs_camera_marks_this_training(
    admin_client: TestClient, coach_client: TestClient, gym: Gym, db: Session
) -> None:
    code = _code(admin_client, gym.a)
    page = coach_client.get("/today/scan", params=gym.key)
    assert page.status_code == 200
    assert "camera=(self)" in page.headers["permissions-policy"]
    _mark(coach_client, gym, gym.a, "absent")  # the coach stands there: a scan corrects it
    told = _scan(coach_client, gym, code)
    assert (told["result"], told["tone"]) == ("marked", "success")
    assert "Вигаданий" in told["name"]
    assert _scan(coach_client, gym, code)["result"] == "already"
    db.expire_all()
    (mark,) = db.scalars(select(AttendanceMark))
    assert (mark.status, mark.source) == ("present", "qr")


def test_the_scanner_tells_nothing_about_others(
    admin_client: TestClient, coach_client: TestClient, gym: Gym, db: Session
) -> None:
    away = club(admin_client, "Чужий")
    stranger = athlete(admin_client, "Сторонній", away)
    told = _scan(coach_client, gym, _code(admin_client, stranger))
    assert (told["result"], told["name"]) == ("not_listed", "")
    assert _scan(coach_client, gym, "nobody-has-this")["result"] == "unknown"
    yesterday = (TODAY - timedelta(days=1)).isoformat()
    told = _scan(coach_client, gym, _code(admin_client, gym.a), day=yesterday)
    assert (told["result"], told["tone"]) == ("refused", "error")
    assert _statuses(db) == {}


def test_another_coach_without_the_member_club_sees_nothing(
    app: FastAPI, admin_client: TestClient, seed: Seed, gym: Gym, db: Session
) -> None:
    other = add_user(db, seed.club, "coach2", COACH_PASSWORD, Role.COACH)
    for resource in ("athlete.core", "training.group", "attendance"):
        body = {"user_id": other.id, "resource": resource, "level": "write"}
        assert admin_client.put("/api/v1/admin/permissions", json=body).status_code == 204
    with TestClient(app) as client:
        web_login(client, "coach2", COACH_PASSWORD)
        assert client.get(API).json()["trainings"] == []
        assert client.get("/today/training", params=gym.key).status_code == 404
        assert _mark(client, gym, gym.a, "present").status_code == 404


# ---- private trainings and "write to the group" ----------------------------------------------


def _private(admin: TestClient, seed: Seed, *people: str, **over: Any) -> str:
    body = {
        "coach_user_id": seed.coach.id,
        "held_on": TODAY.isoformat(),
        "starts_at": "07:30",
        "athlete_ids": list(people),
        **over,
    }
    r = admin.post("/api/v1/private-trainings", json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _extra(client: TestClient) -> list[dict[str, Any]]:
    r = client.get(API)
    assert r.status_code == 200, r.text
    return list(r.json()["extra"])


def test_private_trainings_stand_among_the_coachs_own(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, gym: Gym
) -> None:
    set_level(admin_client, seed, "private_training", "none")
    early = _private(admin_client, seed, gym.a)
    off = _private(admin_client, seed, gym.b, starts_at="20:00", status="cancelled")
    _private(admin_client, seed, gym.b, starts_at="21:00", coach_user_id=seed.admin.id)
    _private(admin_client, seed, gym.a, held_on=(TODAY + timedelta(days=1)).isoformat())
    # No right to private trainings: not a word about them, on the page and in the API.
    assert _extra(coach_client) == []
    page = unescape(coach_client.get("/today").text)
    assert "data-today-extra" not in page and early not in page

    set_level(admin_client, seed, "private_training", "read")
    found = _extra(coach_client)
    assert [(x["time"], x["status"], x["athletes"][0]["name"]) for x in found] == [
        ("07:30", "planned", "Вигаданий Іван"),
        ("20:00", "cancelled", "Приклад Олена"),
    ]
    page = unescape(coach_client.get("/today").text)
    # In the order of the day, before the evening training of the group; each opens its page.
    assert page.index(early) < page.index(f'data-training="{gym.source}"') < page.index(off)
    assert "Приватне тренування" in page and "Скасовано" in page
    assert coach_client.get(found[0]["href"]).status_code == 200

    disable_module(admin_client, "private_training", role="coach")
    assert _extra(coach_client) == []


def test_badges_of_a_private_training_follow_the_rights(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, gym: Gym
) -> None:
    set_level(admin_client, seed, "private_training", "read")
    set_level(admin_client, seed, "medical", "none")
    _private(admin_client, seed, gym.a)
    label = "Немає дійсної довідки"
    assert label not in [f["label"] for f in _extra(coach_client)[0]["athletes"][0]["flags"]]
    assert label not in coach_client.get("/today").text
    set_level(admin_client, seed, "medical", "read")
    assert label in [f["label"] for f in _extra(coach_client)[0]["athletes"][0]["flags"]]
    assert label in coach_client.get("/today").text


def test_a_coach_of_private_trainings_only_starts_on_today(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, gym: Gym
) -> None:
    set_level(admin_client, seed, "private_training", "none")
    set_level(admin_client, seed, "training.group", "none")
    assert coach_client.get("/", follow_redirects=False).status_code == 200
    set_level(admin_client, seed, "private_training", "read")
    # Every coach has this right; the page is for the one who gives such trainings.
    assert coach_client.get("/", follow_redirects=False).status_code == 200
    _private(admin_client, seed, gym.a, held_on=(TODAY + timedelta(days=1)).isoformat())
    assert coach_client.get("/", follow_redirects=False).headers["location"] == "/today"
    page = coach_client.get("/today").text
    assert "Розклад груп вам недоступний" not in page and "data-today-empty" in page


def test_write_to_the_group_opens_the_window_with_the_group(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, gym: Gym
) -> None:
    def keys() -> dict[str, str]:
        return {a["key"]: a["href"] for a in _sheet(coach_client, gym)["actions"]}

    set_level(admin_client, seed, "broadcast", "read")
    assert "broadcast" not in keys() and "Написати групі" not in _page(coach_client, gym)
    set_level(admin_client, seed, "broadcast", "write")
    href = keys()["broadcast"]
    assert "Написати групі" in _page(coach_client, gym)
    window = coach_client.get(href)
    assert window.status_code == 200
    assert re.search(rf'<input[^>]*value="{gym.group["id"]}"[^>]*\bchecked', window.text)
    disable_module(admin_client, "broadcast", role="coach")
    assert "broadcast" not in keys()


# ---- trainings changed for one date ----------------------------------------------------------


def _change(admin: TestClient, gym: Gym, start: str = "18:00", **body: Any) -> None:
    slots = admin.get(f"/api/v1/groups/{gym.group['id']}").json()["slots"]
    slot = next(s["id"] for s in slots if s["starts_at"] == start)
    url = f"/api/v1/groups/{gym.group['id']}/trainings/{slot}/{TODAY.isoformat()}/change"
    r = admin.put(url, json=body)
    assert r.status_code == 200, r.text


def test_a_cancelled_training_is_crossed_out_and_cannot_be_marked(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, gym: Gym, db: Session
) -> None:
    for resource in ("trial", "broadcast"):
        set_level(admin_client, seed, resource, "write")
    assert {a["key"] for a in _sheet(coach_client, gym)["actions"]} == {"trial", "broadcast"}
    _change(admin_client, gym, kind="cancelled", reason="Зал зачинено")
    found = coach_client.get(API).json()["trainings"]
    assert [(t["time"], t["closed"]["moved"], t["closed"]["reason"]) for t in found] == [
        ("18:00", False, "Зал зачинено")
    ]
    page = unescape(coach_client.get("/today").text)
    assert "data-training-closed" in page and "Зал зачинено" in page

    sheet = _sheet(coach_client, gym)
    assert not sheet["can_mark"] and sheet["closed"]["reason"] == "Зал зачинено"
    # Nobody comes to try it, but the group can be told.
    assert [a["key"] for a in sheet["actions"]] == ["broadcast"]
    page = _page(coach_client, gym)
    assert "data-sheet-closed" in page and "data-mark=" not in page
    r = coach_client.get("/today/scan", params=gym.key, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/today/training?")

    # A page opened before the change writes nothing.
    assert _mark(coach_client, gym, gym.a, "present").status_code == 422
    r = coach_client.post(f"{API}/rest", json={**gym.key, "status": "present"})
    assert r.status_code == 422
    form = {**gym.key, "athlete_id": gym.a, "status": "present"}
    r = coach_client.post("/today/mark", data=form, headers={"HX-Request": "true"})
    assert r.status_code == 204 and "HX-Trigger" in r.headers
    assert _statuses(db) == {}


def test_a_moved_training_is_marked_at_its_new_hour(
    admin_client: TestClient, coach_client: TestClient, gym: Gym, db: Session
) -> None:
    _change(
        admin_client,
        gym,
        kind="moved",
        reason="Змагання",
        new_date=TODAY.isoformat(),
        new_starts_at="20:15",
        new_ends_at="21:15",
    )
    found = coach_client.get(API).json()["trainings"]
    assert [(t["time"], t["closed"] and t["closed"]["time"]) for t in found] == [
        ("18:00", "20:15"),
        ("20:15", None),
    ]
    assert _mark(coach_client, gym, gym.a, "present").status_code == 422
    assert _mark(coach_client, gym, gym.a, "present", time="20:15").status_code == 200
    assert _statuses(db) == {gym.a: "present"}


def test_a_substitute_has_the_training_among_the_own(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, gym: Gym
) -> None:
    _change(admin_client, gym, kind="substitute", substitute_user_id=seed.admin.id)
    assert [t["own"] for t in coach_client.get(API).json()["trainings"]] == [False]
    assert [t["own"] for t in admin_client.get(API).json()["trainings"]] == [True]


def test_an_hour_taken_over_from_a_cancelled_training_can_be_marked(
    admin_client: TestClient, coach_client: TestClient, gym: Gym, db: Session
) -> None:
    """18:00 is cancelled and the training of 20:00 comes at 18:00 instead: the two share
    the group and the hour, and the hour means the one that takes place."""
    _slot(admin_client, gym.group["id"], starts_at="20:00", ends_at="21:00")
    _change(admin_client, gym, kind="cancelled", reason="Зал зачинено")
    _change(admin_client, gym, "20:00", kind="moved", new_starts_at="18:00", new_ends_at="20:00")
    assert _sheet(coach_client, gym)["can_mark"]
    assert _mark(coach_client, gym, gym.a, "present").status_code == 200
    assert _statuses(db) == {gym.a: "present"}
    found = coach_client.get(API).json()["trainings"]
    assert sorted(
        (t["time"], bool(t["closed"]), t["present"]) for t in found if t["time"] == "18:00"
    ) == [
        ("18:00", False, 1),
        ("18:00", True, None),
    ]
    page = coach_client.get("/today").text
    assert page.count(f'data-training="{gym.source}"') == 1
    assert page.count("data-training-closed=") == 2
    assert page.count('href="/today/training?') == 2  # the cancelled one has no page left
