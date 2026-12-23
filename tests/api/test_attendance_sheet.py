"""The marking sheet of any day: nobody is present until marked, «Решта присутні» leaves
some to the coach, a notice of absence, marks for approval, and the window with the
phones of an athlete. The people and numbers are invented."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, timedelta
from html import unescape
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.modules.registry import registry
from app.modules.attendance.extensions import ABSENCE_NOTICE, AbsenceNotice
from app.modules.attendance.models import AttendanceMark, AttendanceSession
from tests.api.conftest_b import athlete, club, disable_module, set_level
from tests.api.test_groups import _group, _members, _slot
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed, club_day

TODAY = club_day()
PAST = TODAY - timedelta(days=3)
API = "/api/v1/attendance"
HX = {"HX-Request": "true"}


class Hall:
    """A group of the coach that trained three days ago, with three athletes."""

    def __init__(self, admin: TestClient, seed: Seed) -> None:
        for resource, level in (
            ("athlete.core", "read"),
            ("training.group", "read"),
            ("attendance", "write"),
        ):
            assert set_level(admin, seed, resource, level) == 204
        self.club = club(admin, "Оболонь", [seed.coach.id])
        self.a, self.b, self.c = (
            athlete(admin, name, self.club) for name in ("Вигаданий", "Приклад", "Умовний")
        )
        group = _group(admin, self.club, "Вечірня", coach_user_id=seed.coach.id)
        since = (PAST - timedelta(days=30)).isoformat()
        _slot(admin, group["id"], weekday=PAST.isoweekday(), started_on=since)
        body = {"athlete_ids": [self.a, self.b, self.c], "joined_on": since}
        _members(admin, group["id"], *body["athlete_ids"])
        self.source = f"group:{group['id']}"
        self.group_id = group["id"]


@pytest.fixture
def hall(admin_client: TestClient, seed: Seed, db: Session) -> Hall:
    from app.modules.groups.models import TrainingGroupMember

    made = Hall(admin_client, seed)
    for m in db.scalars(select(TrainingGroupMember)):
        m.joined_on = PAST - timedelta(days=30)
    db.commit()
    return made


def _key(hall: Hall, day: date = PAST) -> dict[str, str]:
    return {"source": hall.source, "time": "18:00", "day": day.isoformat()}


def _web(hall: Hall) -> dict[str, str]:
    return {"source": hall.source, "time": "18:00", "date": PAST.isoformat()}


def _marks(db: Session) -> dict[str, str]:
    db.expire_all()
    return {m.athlete_id: m.status for m in db.scalars(select(AttendanceMark))}


def _tap(client: TestClient, hall: Hall, who: str, status: str | None) -> Any:
    return client.post(f"{API}/marks", json={**_key(hall), "athlete_id": who, "status": status})


def _restrict(admin: TestClient, who: str, level: str = "no_training") -> None:
    body = {"title": "Розтягнення", "level": level, "since": PAST.isoformat()}
    r = admin.post(f"/api/v1/athletes/{who}/restrictions", json=body)
    assert r.status_code == 201, r.text


def _tell(monkeypatch: pytest.MonkeyPatch, said: dict[str, str], module: str = "lessons") -> None:
    """A module where people said they will not come (another module in the real life)."""

    def reasons(
        _session: Session, _club: str, _source: str, _day: date, time: str, ids: Sequence[str]
    ) -> dict[str, str]:
        assert time == "18:00"
        return dict(said)  # also of people the sheet did not ask about

    monkeypatch.setitem(
        registry.get(module).extensions, ABSENCE_NOTICE, [AbsenceNotice(reasons=reasons)]
    )


# ---- a tap saves, nobody is present by default ------------------------------------------------


def test_another_day_is_marked_a_tap_at_a_time(
    coach_client: TestClient, hall: Hall, db: Session
) -> None:
    page = coach_client.get("/attendance", params=_web(hall))
    assert page.status_code == 200 and page.url.path == "/attendance"
    assert page.text.count("data-row-unmarked") == 3 and 'aria-pressed="true"' not in page.text
    assert db.scalars(select(AttendanceSession)).all() == []  # opening records nothing
    form = {**_web(hall), "athlete_id": hall.a, "status": "present"}
    r = coach_client.post("/attendance/mark", data=form, headers=HX)
    assert r.status_code == 200 and f'id="a-{hall.a}"' in r.text and hall.b not in r.text
    assert _marks(db) == {hall.a: "present"}  # the unmarked have no row
    # The pressed button sends the mark back.
    assert re.search(rf'id="m-present-{hall.a}" name="status" value="none"', r.text)
    day = f"/attendance/day?date={PAST.isoformat()}"
    assert "1 / 3" in coach_client.get(day).text
    form["status"] = "none"
    assert coach_client.post("/attendance/mark", data=form, headers=HX).status_code == 200
    assert _marks(db) == {}
    assert "badge-warning" in coach_client.get(day).text  # not marked again


def test_an_unmarked_athlete_counts_nowhere(
    admin_client: TestClient, coach_client: TestClient, hall: Hall
) -> None:
    sheet = _tap(coach_client, hall, hall.a, "present").json()
    assert (sheet["present"], sheet["unmarked"]) == (1, 2)
    (session,) = admin_client.get(f"{API}/sessions").json()
    assert (session["present"], session["absent"]) == (1, 0)
    detail = admin_client.get(f"{API}/sessions/{session['id']}").json()
    assert [m["athlete_id"] for m in detail["marks"]] == [hall.a]


def test_without_script_the_forms_go_back_to_the_sheet(
    coach_client: TestClient, hall: Hall, db: Session
) -> None:
    form = {**_web(hall), "athlete_id": hall.b, "status": "excused"}
    r = coach_client.post("/attendance/mark", data=form, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/attendance?source=")
    note = {**_web(hall), "note": "Спаринги"}
    assert coach_client.post("/attendance/note", data=note).status_code == 200
    db.expire_all()
    assert db.scalars(select(AttendanceSession)).one().note == "Спаринги"
    assert _marks(db) == {hall.b: "excused"}


def test_a_note_waits_for_the_first_mark_and_a_day_must_be_named(
    coach_client: TestClient, hall: Hall, db: Session
) -> None:
    r = coach_client.post("/attendance/note", data={**_web(hall), "note": "Х"}, headers=HX)
    assert r.status_code == 204 and "HX-Trigger" in r.headers
    form = {**_web(hall), "date": "nonsense", "athlete_id": hall.a, "status": "present"}
    r = coach_client.post("/attendance/mark", data=form, headers=HX)
    assert r.status_code == 204 and "HX-Trigger" in r.headers
    assert db.scalars(select(AttendanceSession)).all() == []


def test_what_a_mark_is_refused_for(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, hall: Hall, db: Session
) -> None:
    north = club(admin_client, "Чужий")
    stranger = athlete(admin_client, "Чужинець", north)
    assert _tap(coach_client, hall, stranger, "present").status_code == 422
    assert _tap(coach_client, hall, stranger, None).status_code == 422
    foreign = {"day": PAST.isoformat(), "club": north, "athlete_id": stranger, "status": "present"}
    assert coach_client.post(f"{API}/marks", json=foreign).status_code == 404
    params = {"day": PAST.isoformat(), "club": north}
    assert coach_client.get(f"{API}/sheet", params=params).status_code == 404
    later = {**_key(hall, PAST + timedelta(days=7)), "athlete_id": hall.a, "status": "present"}
    assert coach_client.post(f"{API}/marks", json=later).status_code == 422
    set_level(admin_client, seed, "attendance", "read")
    assert _tap(coach_client, hall, hall.a, "present").status_code == 403
    assert coach_client.get(f"{API}/sheet", params=_key(hall)).json()["can_mark"] is False
    set_level(admin_client, seed, "attendance", "none")
    assert coach_client.get(f"{API}/sheet", params=_key(hall)).status_code == 403
    assert _marks(db) == {}


# ---- the rest ----------------------------------------------------------------------------------


def test_the_rest_present_leaves_the_restricted_to_the_coach(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, hall: Hall, db: Session
) -> None:
    _restrict(admin_client, hall.a)
    # Without the right to restrictions: the name, never the reason.
    page = unescape(coach_client.get("/attendance", params=_web(hall)).text)
    block = page[page.index("data-marks-left") :]
    assert "data-left-excused>" in block  # what «Решта відсутні» does with them
    assert "Вигаданий" in block and "Не тренується" not in page and "Приклад" not in block
    r = coach_client.post(f"{API}/rest", json={**_key(hall), "status": "present"})
    assert r.status_code == 200, r.text
    assert [(s["id"], s["reason"]) for s in r.json()["skipped"]] == [(hall.a, "")]
    assert _marks(db) == {hall.b: "present", hall.c: "present"} and r.json()["unmarked"] == 1
    # With the right, also why.
    set_level(admin_client, seed, "athlete.restriction", "read")
    page = unescape(coach_client.get("/attendance", params=_web(hall)).text)
    assert "Не тренується" in page[page.index("data-marks-left") :]
    assert 'data-rest="present" hidden' in page  # nobody left for it
    r = coach_client.post("/attendance/rest", data={**_web(hall), "status": "present"})
    assert r.status_code == 200 and hall.a not in _marks(db)
    # The coach decides: one's own tap wins.
    assert _tap(coach_client, hall, hall.a, "present").status_code == 200


def test_the_rest_absent_gives_a_valid_reason_to_who_may_not_train(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, hall: Hall, db: Session
) -> None:
    _restrict(admin_client, hall.a)
    _restrict(admin_client, hall.b, "limited")
    # Without the right to restrictions the reason stays unsaid here too.
    r = coach_client.post(f"{API}/rest", json={**_key(hall), "status": "absent"})
    assert r.status_code == 200, r.text
    assert r.json()["skipped"] == [] and r.json()["unmarked"] == 0
    assert [(s["id"], s["reason"]) for s in r.json()["excused"]] == [(hall.a, "")]
    assert _marks(db) == {hall.a: "excused", hall.b: "absent", hall.c: "absent"}
    # On the page the summary line says it.
    for who in (hall.a, hall.b, hall.c):
        assert _tap(coach_client, hall, who, None).status_code == 200
    r = coach_client.post("/attendance/rest", data={**_web(hall), "status": "absent"})
    assert "Поважна причина»." in unescape(r.text) and _marks(db)[hall.a] == "excused"


def test_who_trains_with_limits_is_present_like_the_others(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, hall: Hall, db: Session
) -> None:
    set_level(admin_client, seed, "athlete.restriction", "read")
    _restrict(admin_client, hall.a, "limited")
    page = unescape(coach_client.get("/attendance", params=_web(hall)).text)
    assert "data-marks-left" not in page and "Тренується з обмеженнями" in page
    r = coach_client.post(f"{API}/rest", json={**_key(hall), "status": "present"})
    assert r.json()["skipped"] == [] and set(_marks(db).values()) == {"present"}
    assert len(_marks(db)) == 3
    # The chip stays after the mark.
    page = unescape(coach_client.get("/attendance", params=_web(hall)).text)
    assert "Тренується з обмеженнями" in page


def test_a_notice_goes_before_a_restriction(
    admin_client: TestClient,
    coach_client: TestClient,
    hall: Hall,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _restrict(admin_client, hall.a)
    _tell(monkeypatch, {hall.a: "хвороба"})
    r = coach_client.post(f"{API}/rest", json={**_key(hall), "status": "absent"})
    assert [s["id"] for s in r.json()["skipped"]] == [hall.a] and r.json()["excused"] == []
    assert hall.a not in _marks(db)


def test_who_said_they_will_not_come(
    coach_client: TestClient, hall: Hall, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tell(monkeypatch, {hall.b: "хвороба", "X" * 26: "чуже"})
    page = unescape(coach_client.get("/attendance", params=_web(hall)).text)
    assert page.count("data-absence-notice") == 1 and "Повідомив(ла): хвороба" in page
    assert page.count("mark-btn-asked") == 1 and "чуже" not in page
    assert _marks(db) == {}  # told, not marked
    sheet = coach_client.get(f"{API}/sheet", params=_key(hall)).json()
    assert {a["id"]: a["notice"] for a in sheet["athletes"]}[hall.b] == "хвороба"
    for status in ("present", "absent"):
        r = coach_client.post(f"{API}/rest", json={**_key(hall), "status": status})
        assert [s["id"] for s in r.json()["skipped"]] == [hall.b], status
    assert _tap(coach_client, hall, hall.b, "excused").status_code == 200
    assert _marks(db) == {hall.a: "present", hall.b: "excused", hall.c: "present"}


def test_a_notice_of_a_module_switched_off_is_not_shown(
    admin_client: TestClient, coach_client: TestClient, hall: Hall, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tell(monkeypatch, {hall.b: "хвороба"}, module="lessons")
    url = "/attendance"
    assert "data-absence-notice" in coach_client.get(url, params=_web(hall)).text
    disable_module(admin_client, "lessons")
    assert "data-absence-notice" not in coach_client.get(url, params=_web(hall)).text


# ---- a past day that needs an approval ----------------------------------------------------------


def test_marks_for_approval_go_together(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, hall: Hall, db: Session
) -> None:
    set_level(admin_client, seed, "attendance", "propose")
    page = coach_client.get("/attendance", params=_web(hall)).text
    assert "data-batch" in page and "data-save-bar" in page and "data-sheet-proposes" in page
    assert _tap(coach_client, hall, hall.a, "present").status_code == 422  # not one by one
    form = {
        "held_on": PAST.isoformat(),
        "source": hall.source,
        "start_time": "18:00",
        f"mark.{hall.a}": "present",
        f"mark.{hall.b}": "absent",
        f"mark.{hall.c}": "",  # left unmarked
        "note": "",
    }
    r = coach_client.post("/attendance", data=form, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/attendance/day?date=")
    assert _marks(db) == {}
    (change,) = admin_client.get("/api/v1/changes", params={"status": "pending"}).json()
    r = admin_client.post(f"/api/v1/changes/{change['id']}/approve", json={})
    assert r.status_code == 200, r.text
    assert _marks(db) == {hall.a: "present", hall.b: "absent"}


# ---- the window of an athlete --------------------------------------------------------------------


def _child(admin: TestClient, member_club: str) -> str:
    who = athlete(admin, "Малий", member_club, first="Іван")
    body = {
        "birth_date": (TODAY - timedelta(days=365 * 10)).isoformat(),
        "phone": "+380500000001",
        "parents": [
            {"name": "Приклад Олена", "relation": "mother", "phone": "+380500000002"},
            {"name": "Приклад Петро", "relation": "father", "phone": "+380500000003"},
        ],
        "emergency_name": "Приклад Олена",
        "emergency_phone": "+380500000002",
    }
    r = admin.patch(f"/api/v1/athletes/{who}", json=body)
    assert r.status_code == 200, r.text
    return who


def test_the_window_names_whose_number_it_is(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, hall: Hall
) -> None:
    kid = _child(admin_client, hall.club)
    url = f"/athletes/{kid}/quick"
    set_level(admin_client, seed, "athlete.contacts", "read")
    r = coach_client.get(url, headers=HX)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    html = unescape(r.text)
    # A minor's parents first; the number the emergency contact shares stands once.
    calls = re.findall(r'btn-primary" href="tel:(\+\d+)"', html)
    assert calls == ["+380500000002", "+380500000003", "+380500000001"]
    assert "Мати: Приклад Олена" in html and f'href="/athletes/{kid}"' in html
    # Without the right to contacts: not a digit, and the page says why.
    set_level(admin_client, seed, "athlete.contacts", "none")
    html = coach_client.get(url, headers=HX).text
    assert "tel:" not in html and "50000000" not in html and "data-quick-denied" in html
    assert "Приклад" not in html
    # An address of its own it is not.
    r = coach_client.get(url, follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (303, f"/athletes/{kid}")
    set_level(admin_client, seed, "athlete.core", "none")
    assert coach_client.get(url, headers=HX).status_code == 403


def test_the_window_is_of_ones_own_athletes_only(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, hall: Hall
) -> None:
    kid = _child(admin_client, club(admin_client, "Чужий"))
    set_level(admin_client, seed, "athlete.contacts", "read")
    r = coach_client.get(f"/athletes/{kid}/quick", headers=HX)
    assert r.status_code == 404 and "tel:" not in r.text


def test_the_name_opens_the_window_only_with_the_section(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, hall: Hall
) -> None:
    page = coach_client.get("/attendance", params=_web(hall)).text
    assert page.count("data-athlete-quick=") == 3 and 'id="athlete-quick"' in page
    ui_set(admin_client, "nav:/athletes", False, seed.coach.id)
    page = coach_client.get("/attendance", params=_web(hall)).text
    assert "data-athlete-quick" not in page and 'id="athlete-quick"' not in page


def test_a_message_to_one_follows_the_right(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, hall: Hall
) -> None:
    url, link = f"/athletes/{hall.a}/quick", 'action="/broadcasts/start"'
    assert link in admin_client.get(url, headers=HX).text
    assert link not in coach_client.get(url, headers=HX).text
    set_level(admin_client, seed, "broadcast", "write")
    assert link in coach_client.get(url, headers=HX).text
    ui_set(admin_client, "nav:/broadcasts", False, seed.coach.id)
    assert link not in coach_client.get(url, headers=HX).text


def test_numbers_of_a_report_and_of_the_printed_sheet_call(
    admin_client: TestClient, hall: Hall
) -> None:
    kid = _child(admin_client, hall.club)
    columns = [("c", c) for c in ("last_name", "phone", "parents_phone")]
    page = admin_client.get("/reports", params=[("ds", "athletes"), *columns]).text
    for n in (1, 2, 3):
        assert f'href="tel:+38050000000{n}"' in page
    csv = admin_client.get("/reports/export.csv", params=[("ds", "athletes"), *columns])
    assert "tel:" not in csv.content.decode("utf-8-sig")
    sheet = admin_client.get(f"/athletes/{kid}/sheet").text
    assert sheet.count('href="tel:+38050000000') == 4
