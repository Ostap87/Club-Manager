"""What keeps the attendance honest: a past sheet keeps its day and its member club, one
training has one sheet (the lock and the unique index), an athlete present on another
sheet of the day is shown before the second mark, the door leaves the coach's "excused"
alone, a day before 2000 is refused, a training is cancelled under the lock of the marks.
The people and numbers are invented."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, time, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import get_db, utcnow
from app.modules.attendance.models import AttendanceMark, AttendanceSession
from app.modules.attendance.service import MIN_DAY, AttendanceService
from app.modules.groups.changes import ChangeService
from app.modules.trials.service import newcomers
from tests.api import test_attendance_sheet
from tests.api.conftest_b import athlete, club, set_level
from tests.api.test_attendance_qr import Hall as QrHall
from tests.api.test_attendance_qr import _at, _fresh_limiter, _scan  # noqa: F401
from tests.api.test_attendance_sheet import PAST, Hall, _key, _marks, _tap
from tests.api.test_attention import _of
from tests.api.test_groups import _group, _members, _slot
from tests.api.test_membership_sessions import _membership, _numbers, _plan
from tests.api.test_session_changes import _cancel, _slot_id
from tests.conftest import Seed, club_day

TODAY = club_day()
API = "/api/v1/attendance"
HX = {"HX-Request": "true"}
TWINS = "attendance.twin_sheets"
hall = test_attendance_sheet.hall  # the fixture: a group that trained three days ago


def _pending(admin: TestClient) -> list[dict[str, Any]]:
    return list(admin.get("/api/v1/changes", params={"status": "pending"}).json())


def _write_locked(settings: Settings) -> bool:
    """Is the write lock of the database taken now (by the request under test)?"""
    conn = sqlite3.connect(settings.data_dir / "scm.db", timeout=0, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ROLLBACK")
        return False
    except sqlite3.OperationalError:
        return True
    finally:
        conn.close()


def _sessions(db: Session) -> list[AttendanceSession]:
    db.expire_all()
    return list(db.scalars(select(AttendanceSession).order_by(AttendanceSession.id)))


# ---- 1. a recorded sheet keeps its day and its member club --------------------------------


def test_a_past_sheet_goes_for_approval_whatever_day_the_form_names(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, hall: Hall, db: Session
) -> None:
    assert _tap(admin_client, hall, hall.a, "present").status_code == 200
    sid = db.scalars(select(AttendanceSession.id)).one()
    set_level(admin_client, seed, "attendance", "propose")
    form = {
        "session_id": sid,
        "held_on": TODAY.isoformat(),  # the sheet is three days old
        f"mark.{hall.a}": "absent",
        f"mark.{hall.b}": "present",
    }
    r = coach_client.post("/attendance", data=form, follow_redirects=False)
    assert r.status_code == 303
    assert _marks(db) == {hall.a: "present"}
    (change,) = _pending(admin_client)
    assert change["entity_id"] == sid
    assert db.get(AttendanceSession, sid).held_on == PAST  # type: ignore[union-attr]


def test_the_form_of_a_sheet_cannot_name_another_member_club(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    for resource, level in (("athlete.core", "read"), ("attendance", "write")):
        assert set_level(admin_client, seed, resource, level) == 204
    first = club(admin_client, "Перший", [seed.coach.id])
    second = club(admin_client, "Другий", [seed.coach.id])
    mine = athlete(admin_client, "Перший", first)
    other = athlete(admin_client, "Другий", second)
    body = {"day": TODAY.isoformat(), "club": first, "athlete_id": mine, "status": "present"}
    assert coach_client.post(f"{API}/marks", json=body).status_code == 200
    sid = db.scalars(select(AttendanceSession.id)).one()
    form = {"session_id": sid, "member_club_id": second, f"mark.{other}": "present"}
    r = coach_client.post("/attendance", data=form, follow_redirects=False)
    assert r.status_code == 303 and "session=" not in r.headers["location"]
    assert _marks(db) == {mine: "present"}
    assert db.get(AttendanceSession, sid).member_club_id == first  # type: ignore[union-attr]


# ---- 2. one training, one sheet -------------------------------------------------------------


@contextmanager
def _watched_find(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> Iterator[list[bool]]:
    """Every look for the sheet of a training, with whether the write lock was held."""
    seen: list[bool] = []
    real = AttendanceService.find

    def find(self: Any, *args: Any, **kw: Any) -> Any:
        seen.append(_write_locked(settings))
        return real(self, *args, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(AttendanceService, "find", find)
        yield seen


def _body(hall: Hall, day: date = PAST) -> dict[str, Any]:
    return {
        "held_on": day.isoformat(),
        "source": hall.source,
        "start_time": "18:00",
        "marks": [{"athlete_id": hall.a, "status": "present"}],
    }


def test_the_api_looks_for_the_sheet_under_the_write_lock(
    admin_client: TestClient, hall: Hall, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _watched_find(monkeypatch, settings) as seen:
        assert admin_client.post(f"{API}/sessions", json=_body(hall)).status_code == 201
    assert seen and all(seen)


def test_the_form_looks_for_the_sheet_under_the_write_lock(
    admin_client: TestClient, hall: Hall, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    form = {
        "held_on": PAST.isoformat(),
        "source": hall.source,
        "start_time": "18:00",
        f"mark.{hall.a}": "present",
    }
    with _watched_find(monkeypatch, settings) as seen:
        r = admin_client.post("/attendance", data=form, follow_redirects=False)
    assert r.status_code == 303 and "session=" in r.headers["location"]
    assert seen and all(seen)


def test_an_approval_looks_for_the_sheet_under_the_write_lock(
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
    hall: Hall,
    db: Session,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_level(admin_client, seed, "attendance", "propose")
    r = coach_client.post(f"{API}/sessions", json=_body(hall))
    assert r.status_code == 202, r.text
    with _watched_find(monkeypatch, settings) as seen:
        r = admin_client.post(f"/api/v1/changes/{r.json()['change_id']}/approve", json={})
        assert r.status_code == 200, r.text
    assert seen and all(seen)
    assert _marks(db) == {hall.a: "present"}


def test_two_posts_of_one_training_at_once_make_one_sheet(
    admin_client: TestClient, hall: Hall, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second request arrives when the first has looked for the sheet and has not
    written it yet: it waits for the lock (here it gives up, the first one never ends)."""
    inner: list[Any] = []
    real = AttendanceService.apply

    def apply(self: Any, data: Any, existing: Any, **kw: Any) -> Any:
        if not inner:
            inner.append(None)
            try:
                inner[0] = admin_client.post(f"{API}/sessions", json=_body(hall)).status_code
            except OperationalError as exc:
                inner[0] = exc
        return real(self, data, existing, **kw)

    monkeypatch.setattr(AttendanceService, "apply", apply)
    assert admin_client.post(f"{API}/sessions", json=_body(hall)).status_code == 201
    # "database is locked": it had to wait for the first one, which never ended.
    assert isinstance(inner[0], OperationalError) or inner[0] >= 500
    assert len(_sessions(db)) == 1
    assert _marks(db) == {hall.a: "present"}


def _sheet(seed: Seed, hall: Hall, **over: Any) -> AttendanceSession:
    values: dict[str, Any] = {
        "club_id": seed.club.id,
        "member_club_id": hall.club,
        "held_on": PAST,
        "start_time": time(18, 0),
        "source": hall.source,
    }
    return AttendanceSession(**{**values, **over})


def _present(seed: Seed, sheet: AttendanceSession, who: str) -> AttendanceSession:
    sheet.marks.append(AttendanceMark(club_id=seed.club.id, athlete_id=who, status="present"))
    return sheet


@pytest.mark.parametrize("hour", [time(18, 0), None])
def test_the_database_refuses_a_second_live_sheet_of_one_training(
    seed: Seed, hall: Hall, db: Session, hour: time | None
) -> None:
    db.add(_sheet(seed, hall, start_time=hour))
    db.commit()
    db.add(_sheet(seed, hall, start_time=hour))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    # Another hour, another day, a deleted sheet and the lists of the member club are
    # not the same training.
    db.add_all(
        [
            _sheet(seed, hall, start_time=time(19, 0)),
            _sheet(seed, hall, start_time=hour, held_on=PAST - timedelta(days=7)),
            _sheet(seed, hall, start_time=hour, deleted_at=utcnow()),
            _sheet(seed, hall, start_time=None, source=None),
            _sheet(seed, hall, start_time=None, source=None),
        ]
    )
    db.commit()


def test_a_sheet_the_database_refuses_is_a_plain_message(
    admin_client: TestClient, hall: Hall, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever lets a second sheet through (here nothing is ever found), the index
    stops it, and the person is told in words."""
    monkeypatch.setattr(AttendanceService, "find", lambda *a, **kw: None)
    assert admin_client.post(f"{API}/sessions", json=_body(hall)).status_code == 201
    r = admin_client.post(f"{API}/sessions", json=_body(hall))
    assert r.status_code == 422, r.text
    assert r.json()["errors"] == {"_": "attendance.error.same_training"}
    form = {
        "held_on": PAST.isoformat(),
        "source": hall.source,
        "start_time": "18:00",
        f"mark.{hall.b}": "present",
    }
    r = admin_client.post("/attendance", data=form, follow_redirects=False)
    assert r.status_code == 303 and "session=" not in r.headers["location"]
    assert len(_sessions(db)) == 1 and _marks(db) == {hall.a: "present"}


def test_a_restore_puts_the_empty_sheet_beside_it_away(
    admin_client: TestClient, hall: Hall, db: Session
) -> None:
    _tap(admin_client, hall, hall.a, "present")
    first = db.scalars(select(AttendanceSession.id)).one()
    assert admin_client.delete(f"{API}/sessions/{first}").status_code == 204
    _tap(admin_client, hall, hall.b, "present")
    _tap(admin_client, hall, hall.b, None)
    assert admin_client.post(f"{API}/sessions/{first}/restore").status_code == 200
    live = [s for s in _sessions(db) if s.deleted_at is None]
    assert [s.id for s in live] == [first]
    assert _marks(db) == {hall.a: "present"}


def test_sheets_doubled_before_the_rule_wait_for_the_administrator(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, hall: Hall, db: Session
) -> None:
    """Two sheets of one training that were there before the index: the migration marks
    one of them (``twin``), nothing is deleted, and «Потребує уваги» names the training
    until one sheet is left."""
    kept = _present(seed, _sheet(seed, hall), hall.a)
    extra = _present(seed, _sheet(seed, hall, twin=True), hall.a)
    db.add_all([kept, extra])
    db.commit()
    (item,) = _of(admin_client, TWINS)
    assert "Вечірня" in item["subject"] and "18:00" in item["subject"]
    assert PAST.isoformat() in item["href"]
    assert _of(coach_client, TWINS) == []
    assert admin_client.delete(f"{API}/sessions/{kept.id}").status_code == 204
    assert _of(admin_client, TWINS) == []
    # The one that is left is the sheet of the training again: the index guards it.
    db.expire_all()
    assert db.get(AttendanceSession, extra.id).twin is False  # type: ignore[union-attr]
    db.add(_sheet(seed, hall))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


# ---- 3. present on another sheet of the day -----------------------------------------------


def _club_key(hall: Hall) -> dict[str, str]:
    return {"club": hall.club, "day": PAST.isoformat()}


def _rows(client: TestClient, key: dict[str, str]) -> dict[str, dict[str, Any]]:
    r = client.get(f"{API}/sheet", params=key)
    assert r.status_code == 200, r.text
    return {a["id"]: a for a in r.json()["athletes"]}


def test_the_sheet_says_who_is_present_on_another_sheet_of_the_day(
    admin_client: TestClient, hall: Hall
) -> None:
    assert _tap(admin_client, hall, hall.a, "present").status_code == 200
    assert _tap(admin_client, hall, hall.b, "absent").status_code == 200
    rows = _rows(admin_client, _club_key(hall))
    assert rows[hall.a]["elsewhere"] == "18:00, Вечірня"
    assert rows[hall.b]["elsewhere"] == "" and rows[hall.c]["elsewhere"] == ""
    # The sheet the mark is on does not point at itself.
    assert _rows(admin_client, _key(hall))[hall.a]["elsewhere"] == ""
    html = admin_client.get("/attendance", params={"club": hall.club, "date": PAST.isoformat()})
    assert html.status_code == 200
    assert html.text.count("data-elsewhere") == 1
    assert "Уже є відмітка «Присутній» цього дня: 18:00, Вечірня" in html.text
    # The answer to a mark says it too: the coach sees it before and after the tap.
    body = {**_club_key(hall), "athlete_id": hall.a, "status": "present"}
    r = admin_client.post(f"{API}/marks", json=body)
    assert r.status_code == 200
    answered = {a["id"]: a for a in r.json()["athletes"]}
    assert answered[hall.a]["elsewhere"] == "18:00, Вечірня"
    # And the group's sheet now names the list of the member club.
    assert _rows(admin_client, _key(hall))[hall.a]["elsewhere"] == "Оболонь"
    form = {"club": hall.club, "date": PAST.isoformat(), "athlete_id": hall.a, "status": "none"}
    row = admin_client.post("/attendance/mark", data={**form, "was": "present"}, headers=HX)
    assert row.status_code == 200 and "data-elsewhere" in row.text


def test_the_rest_present_skips_who_is_present_elsewhere_until_confirmed(
    admin_client: TestClient, hall: Hall, db: Session
) -> None:
    assert _tap(admin_client, hall, hall.a, "present").status_code == 200
    sheet = db.scalars(select(AttendanceSession.id)).one()

    def here() -> dict[str, str]:
        db.expire_all()
        marks = db.scalars(select(AttendanceMark).where(AttendanceMark.session_id != sheet))
        return {m.athlete_id: m.status for m in marks}

    r = admin_client.post(f"{API}/rest", json={**_club_key(hall), "status": "present"})
    assert r.status_code == 200, r.text
    assert [(s["id"], s["reason"]) for s in r.json()["skipped"]] == [
        (hall.a, "Уже є відмітка «Присутній» цього дня: 18:00, Вечірня")
    ]
    assert here() == {hall.b: "present", hall.c: "present"}
    body = {**_club_key(hall), "status": "present", "twice": True}
    r = admin_client.post(f"{API}/rest", json=body)
    assert r.status_code == 200 and r.json()["skipped"] == []
    assert here() == {hall.a: "present", hall.b: "present", hall.c: "present"}


def _later(admin: TestClient, db: Session, hall: Hall, group_id: str) -> dict[str, str]:
    """A training of ``group_id`` at 20:00 of the day the hall trained; its key."""
    from app.modules.groups.models import TrainingGroupMember

    since = (PAST - timedelta(days=30)).isoformat()
    _slot(admin, group_id, weekday=PAST.isoweekday(), start="20:00", end="21:00", started_on=since)
    for m in db.scalars(select(TrainingGroupMember)):
        m.joined_on = PAST - timedelta(days=30)
    db.commit()
    return {"source": f"group:{group_id}", "time": "20:00", "day": PAST.isoformat()}


def test_another_hour_of_the_same_group_is_told_and_not_asked_about(
    admin_client: TestClient, hall: Hall, db: Session
) -> None:
    """Two trainings of one group in a day are real: the row says where the athlete was,
    «Решта присутні» marks everybody and the page has no box to tick."""
    assert _tap(admin_client, hall, hall.a, "present").status_code == 200
    key = _later(admin_client, db, hall, hall.group_id)
    assert _rows(admin_client, key)[hall.a]["elsewhere"] == "18:00, Вечірня"
    web = {"source": key["source"], "time": "20:00", "date": PAST.isoformat()}
    page = admin_client.get("/attendance", params=web).text
    assert page.count("data-elsewhere") == 1
    assert 'name="twice"' not in page and "data-left=" not in page
    r = admin_client.post(f"{API}/rest", json={**key, "status": "present"})
    assert r.status_code == 200 and r.json()["skipped"] == []
    assert r.json()["present"] == 3 and r.json()["unmarked"] == 0


def test_another_group_is_asked_about(admin_client: TestClient, hall: Hall, db: Session) -> None:
    assert _tap(admin_client, hall, hall.a, "present").status_code == 200
    other = _group(admin_client, hall.club, "Друга")
    _members(admin_client, other["id"], hall.a, hall.b)
    key = _later(admin_client, db, hall, other["id"])
    assert _rows(admin_client, key)[hall.a]["elsewhere"] == "18:00, Вечірня"
    web = {"source": key["source"], "time": "20:00", "date": PAST.isoformat()}
    page = admin_client.get("/attendance", params=web).text
    assert 'name="twice"' in page and f'data-left="{hall.a}"' in page
    r = admin_client.post(f"{API}/rest", json={**key, "status": "present"})
    assert r.status_code == 200 and [s["id"] for s in r.json()["skipped"]] == [hall.a]
    assert r.json()["present"] == 1 and r.json()["unmarked"] == 1
    r = admin_client.post(f"{API}/rest", json={**key, "status": "present", "twice": True})
    assert r.status_code == 200 and r.json()["skipped"] == [] and r.json()["present"] == 2


def test_the_rest_absent_does_not_ask_about_another_sheet(
    admin_client: TestClient, hall: Hall, db: Session
) -> None:
    assert _tap(admin_client, hall, hall.a, "present").status_code == 200
    r = admin_client.post(f"{API}/rest", json={**_club_key(hall), "status": "absent"})
    assert r.status_code == 200 and r.json()["skipped"] == []
    assert r.json()["unmarked"] == 0


def test_the_page_asks_before_the_rest_present_marks_them_twice(
    admin_client: TestClient, hall: Hall, db: Session
) -> None:
    assert _tap(admin_client, hall, hall.a, "present").status_code == 200
    where = {"club": hall.club, "date": PAST.isoformat()}
    page = admin_client.get("/attendance", params=where).text
    assert 'name="twice"' in page and f'data-left="{hall.a}"' in page
    r = admin_client.post(
        "/attendance/rest", data={**where, "status": "present"}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"].endswith("#marks-left")
    assert sorted(_marks(db).values()) == ["present", "present", "present"]  # a once, b, c
    r = admin_client.post(
        "/attendance/rest",
        data={**where, "status": "present", "twice": "1"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    db.expire_all()
    assert len(db.scalars(select(AttendanceMark)).all()) == 4


def test_todays_training_asks_too(
    admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = QrHall(admin_client)
    _at(monkeypatch, "18:02")
    body = {"day": TODAY.isoformat(), "club": h.club, "athlete_id": h.athlete, "status": "present"}
    assert admin_client.post(f"{API}/marks", json=body).status_code == 200
    key = {"source": f"group:{h.group['id']}", "time": "18:00"}
    r = admin_client.get("/api/v1/today/training", params=key)
    assert r.status_code == 200, r.text
    assert [a["elsewhere"] for a in r.json()["athletes"]] == ["Оболонь"]
    r = admin_client.post("/api/v1/today/rest", json={**key, "status": "present"})
    assert r.status_code == 200 and [s["id"] for s in r.json()["skipped"]] == [h.athlete]
    assert len(db.scalars(select(AttendanceMark)).all()) == 1
    form = {**key, "status": "present", "twice": "1"}
    r = admin_client.post("/today/rest", data=form, follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    assert len(db.scalars(select(AttendanceMark)).all()) == 2


def test_who_is_elsewhere_costs_the_sheet_no_query_per_athlete(
    admin_client: TestClient, hall: Hall
) -> None:
    def selects(make: Callable[[], Any]) -> int:
        seen: list[str] = []

        def note(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
            seen.append(statement)

        engine = get_db().engine
        event.listen(engine, "before_cursor_execute", note)
        try:
            make()
        finally:
            event.remove(engine, "before_cursor_execute", note)
        return len(seen)

    def sheet() -> Any:
        return admin_client.get(f"{API}/sheet", params=_club_key(hall))

    assert _tap(admin_client, hall, hall.a, "present").status_code == 200
    one = selects(sheet)
    for who in (hall.b, hall.c):
        assert _tap(admin_client, hall, who, "present").status_code == 200
    assert selects(sheet) == one


# ---- 4. the door and the coach's "excused" -----------------------------------------------


def test_the_door_leaves_the_coachs_excused_alone(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = QrHall(admin_client)
    membership = _membership(admin_client, h.athlete, _plan(admin_client, sessions=8))
    _at(monkeypatch, "18:02")
    key = {"day": TODAY.isoformat(), "source": f"group:{h.group['id']}", "time": "18:00"}
    body = {**key, "athlete_id": h.athlete, "status": "excused"}
    assert admin_client.post(f"{API}/marks", json=body).status_code == 200
    before = _numbers(admin_client, membership["id"])
    told = _scan(app, h.device, h.code)
    assert told["result"] == "by_coach" and told["tone"] == "warning"
    db.expire_all()
    assert [(m.status, m.source) for m in db.scalars(select(AttendanceMark))] == [("excused", None)]
    assert _numbers(admin_client, membership["id"]) == before
    # A latecomer the coach marked "absent" is still let in.
    assert admin_client.post(f"{API}/marks", json={**body, "status": "absent"}).status_code == 200
    assert _scan(app, h.device, h.code)["result"] == "marked"


# ---- 5. a day before 2000 ---------------------------------------------------------------------

EARLY = {"date": "attendance.error.early"}


@pytest.mark.parametrize("day", ["0001-01-01", "0001-01-02", "1999-12-31"])
def test_a_day_before_2000_is_refused_everywhere(
    admin_client: TestClient, hall: Hall, db: Session, day: str
) -> None:
    group = {"day": day, "source": hall.source, "time": "18:00"}
    lists = {"day": day, "club": hall.club}
    for key in (group, lists):
        r = admin_client.get(f"{API}/sheet", params=key)
        assert r.status_code == 422 and r.json()["errors"] == EARLY, r.text
        r = admin_client.post(
            f"{API}/marks", json={**key, "athlete_id": hall.a, "status": "present"}
        )
        assert r.status_code == 422 and r.json()["errors"] == EARLY, r.text
        r = admin_client.post(f"{API}/rest", json={**key, "status": "absent"})
        assert r.status_code == 422 and r.json()["errors"] == EARLY, r.text
    marks = [{"athlete_id": hall.a, "status": "present"}]
    for body in (
        {"held_on": day, "member_club_id": hall.club, "marks": marks},
        {"held_on": day, "source": hall.source, "start_time": "18:00", "marks": marks},
    ):
        r = admin_client.post(f"{API}/sessions", json=body)
        assert r.status_code == 422, r.text
        assert r.json()["errors"] == {"held_on": "attendance.error.early"}
    for where in ({"source": hall.source}, {"member_club_id": hall.club}):
        r = admin_client.get(f"{API}/roster", params={**where, "held_on": day})
        assert r.status_code == 422, r.text
        assert r.json()["errors"] == {"held_on": "attendance.error.early"}
    # The pages: back to the days, with the reason; a tap is refused in words.
    for where in ({"source": hall.source, "time": "18:00"}, {"club": hall.club}):
        r = admin_client.get("/attendance", params={**where, "date": day}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/attendance/day")
        form = {**where, "date": day, "athlete_id": hall.a, "status": "present"}
        assert admin_client.post("/attendance/mark", data=form, headers=HX).status_code == 204
        r = admin_client.post(
            "/attendance/rest", data={**where, "date": day, "status": "absent"}, headers=HX
        )
        assert r.status_code == 204
    form = {"held_on": day, "member_club_id": hall.club, f"mark.{hall.a}": "present"}
    r = admin_client.post("/attendance", data=form, follow_redirects=False)
    assert r.status_code == 303 and "session=" not in r.headers["location"]
    r = admin_client.get("/attendance/day", params={"date": day})
    assert r.status_code == 200 and f'value="{MIN_DAY.isoformat()}"' in r.text
    assert _sessions(db) == []


def test_the_first_day_of_2000_is_a_day(admin_client: TestClient, hall: Hall) -> None:
    r = admin_client.get(f"{API}/sheet", params={"day": "2000-01-01", "club": hall.club})
    assert r.status_code == 200, r.text


def test_a_sheet_of_the_year_one_that_is_there_still_opens(
    admin_client: TestClient, seed: Seed, hall: Hall, db: Session
) -> None:
    """Made through the API before the bound: it is on the journal, so it must open (to
    be looked at and deleted)."""
    old = _present(seed, _sheet(seed, hall, held_on=date.min, source=None, start_time=None), hall.a)
    db.add(old)
    db.commit()
    r = admin_client.get(f"{API}/sheet", params={"session": old.id})
    assert r.status_code == 200 and r.json()["present"] == 1
    assert admin_client.get("/attendance", params={"session": old.id}).status_code == 200
    assert admin_client.get(f"/attendance/sessions/{old.id}").status_code == 200
    assert admin_client.delete(f"{API}/sessions/{old.id}").status_code == 204


def test_newcomers_of_the_first_day_there_is(seed: Seed, hall: Hall, db: Session) -> None:
    assert newcomers(db, seed.club.id, [hall.a], date.min) == set()
    assert newcomers(db, seed.club.id, [hall.a], date.min + timedelta(days=1)) == set()


# ---- 6. a training is cancelled under the lock of the marks ---------------------------------


def test_a_training_is_cancelled_under_the_lock_of_the_marks(
    admin_client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = QrHall(admin_client)
    group = h.group["id"]
    slot = _slot_id(admin_client, group)
    seen: list[bool] = []
    real = ChangeService._refuse_marked

    def refuse(self: Any, *args: Any, **kw: Any) -> None:
        seen.append(_write_locked(settings))
        real(self, *args, **kw)

    monkeypatch.setattr(ChangeService, "_refuse_marked", refuse)
    _cancel(admin_client, group, slot)
    assert seen == [True]
    # Calling the cancellation off looks at the sheets too.
    path = f"/api/v1/groups/{group}/trainings/{slot}/{TODAY.isoformat()}/change/withdraw"
    assert admin_client.post(path).status_code == 200
    assert seen == [True, True]
