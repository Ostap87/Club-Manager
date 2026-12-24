"""How an athlete has been coming: what is counted, for which days, who sees it."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core import clock
from app.modules.attendance.models import AttendanceMark, AttendanceSession
from app.modules.attendance.picture import Query, ask
from tests.api.conftest_b import athlete, club, disable_module, set_level
from tests.api.test_membership_freeze import _freeze, _membership, _plan
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.conftest import Seed

TODAY = date(2026, 3, 18)  # a Wednesday


@pytest.fixture(autouse=True)
def today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clock, "_utcnow", lambda: datetime(2026, 3, 18, 10, tzinfo=UTC))


def mark(
    db: Session, seed: Seed, member_club: str, who: str, on: date, status: str, **extra: Any
) -> AttendanceSession:
    s = AttendanceSession(club_id=seed.club.id, member_club_id=member_club, held_on=on, **extra)
    db.add(s)
    db.flush()
    db.add(AttendanceMark(club_id=seed.club.id, session_id=s.id, athlete_id=who, status=status))
    db.commit()
    return s


def told(client: TestClient, who: str, base: str = "/api/v1/attendance", **q: str) -> Any:
    path = f"{base}/athletes/{who}" + ("" if base.endswith("attendance") else "/attendance")
    r = client.get(path, params=q)
    assert r.status_code == 200, r.text
    return r.json()


def test_days_are_counted_not_sheets(admin_client: TestClient, db: Session, seed: Seed) -> None:
    north = club(admin_client, "Північ")
    a = athlete(admin_client, "Денний", north)

    def put(day: int, status: str, **extra: Any) -> None:
        mark(db, seed, north, a, date(2026, 3, day), status, **extra)

    put(2, "present", start_time=time(10))  # two trainings of one day
    put(2, "present", start_time=time(18))
    put(3, "present", start_time=time(10))  # came once, missed the other one
    put(3, "absent", start_time=time(18))
    put(4, "absent")
    put(5, "excused")
    # One training on two sheets from before the unique index.
    put(6, "present", start_time=time(18), source="group:x")
    put(6, "present", start_time=time(18), source="group:x", twin=True)
    # The two sheets disagree: the athlete was seen.
    put(9, "absent", start_time=time(18), source="group:x")
    put(9, "present", start_time=time(18), source="group:x", twin=True)
    deleted = mark(db, seed, north, a, date(2026, 3, 10), "absent")
    deleted.deleted_at = datetime(2026, 3, 11)
    db.commit()

    out = told(admin_client, a, period="month")
    assert (out["present"], out["total"], out["excused"]) == (4, 5, 1)
    assert (out["pct"], out["trainings"], out["last_visit"]) == (80, 5, "2026-03-09")
    assert {d["date"][-2:]: d["status"] for d in out["days"]} == {
        "02": "present",
        "03": "present",
        "04": "absent",
        "05": "excused",
        "06": "present",
        "09": "present",
    }


def test_a_pause_is_not_an_absence(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    north = club(admin_client, "Північ", [seed.coach.id])
    a = athlete(admin_client, "Паузенко", north)
    m = _membership(
        admin_client,
        a,
        _plan(admin_client),
        start_date="2026-03-01",
        end_date="2026-03-20",
    )
    _freeze(admin_client, m, date(2026, 3, 5), date(2026, 3, 8))
    for day, status in ((4, "absent"), (5, "absent"), (6, "present"), (8, "absent")):
        mark(db, seed, north, a, date(2026, 3, day), status)
    mark(db, seed, north, a, date(2026, 3, 9), "present")
    out = told(admin_client, a, period="month")
    assert (out["present"], out["total"], out["not_counted"]) == (2, 3, 2)

    # The figures are the same for everybody; the word only for whom memberships are open.
    url = f"/attendance/athletes/{a}?view=numbers"
    assert "Пауза в абонементі" in admin_client.get(url).text
    assert set_level(admin_client, seed, "membership", "none") == 204
    page = coach_client.get(url).text
    assert "Не рахується" in page and "Пауза" not in page
    assert told(coach_client, a, period="month")["total"] == 3

    # Another membership is valid on those days: the athlete was expected.
    _membership(
        admin_client,
        a,
        _plan(admin_client, name="Другий"),
        start_date="2026-03-01",
        end_date="2026-03-31",
    )
    out = told(admin_client, a, period="month")
    assert (out["present"], out["total"], out["not_counted"]) == (2, 5, 0)


def test_private_trainings_are_their_own_line(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    north = club(admin_client, "Північ", [seed.coach.id])
    a = athlete(admin_client, "Приватний", north)
    mark(db, seed, north, a, date(2026, 3, 10), "absent")
    for coach, day in ((seed.admin.id, "2026-03-10"), (seed.coach.id, "2026-03-11")):
        body = {
            "athlete_ids": [a],
            "held_on": day,
            "starts_at": "12:00",
            "coach_user_id": coach,
            "status": "held",
        }
        r = admin_client.post("/api/v1/private-trainings", json=body)
        assert r.status_code == 201, r.text
    out = told(admin_client, a)
    assert (out["present"], out["total"], out["private"], out["trainings"]) == (0, 1, 2, 0)
    assert out["last_visit"] is None
    assert [(d["status"], d["private"]) for d in out["days"]] == [("absent", 1), (None, 1)]
    assert "Приватних тренувань" in admin_client.get(f"/attendance/athletes/{a}?view=numbers").text
    # A coach sees the own ones, and none without the right.
    assert set_level(admin_client, seed, "private_training", "read") == 204
    assert told(coach_client, a)["private"] == 1
    assert set_level(admin_client, seed, "private_training", "none") == 204
    assert told(coach_client, a)["private"] == 0


def test_a_cancelled_or_moved_training_is_nobodys_absence(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The sheet of the old day refuses marks, and a training with marks is not cancelled;
    what is left of it is an empty sheet, which says nothing."""
    north = club(admin_client, "Північ")
    a = athlete(admin_client, "Перенесений", north)
    empty = AttendanceSession(
        club_id=seed.club.id,
        member_club_id=north,
        held_on=date(2026, 3, 11),
        start_time=time(18),
        source="group:x",
    )
    db.add(empty)
    db.commit()
    mark(db, seed, north, a, date(2026, 3, 12), "present", start_time=time(18), source="group:x")
    out = told(admin_client, a)
    assert (out["present"], out["total"], len(out["days"])) == (1, 1, 1)


def own(first: str, last: str) -> dict[str, str]:
    return {"period": "dates", "from": first, "to": last}


@pytest.mark.parametrize(
    ("params", "first", "last", "by"),
    [
        ({}, date(2026, 1, 1), TODAY, "week"),
        ({"period": "month"}, date(2026, 3, 1), TODAY, "week"),
        ({"period": "season"}, date(2025, 9, 1), TODAY, "month"),
        ({"period": "year"}, date(2025, 4, 1), TODAY, "month"),
        ({"period": "year", "by": "week"}, date(2025, 4, 1), TODAY, "month"),
        ({"period": "nonsense", "by": "x", "view": "y"}, date(2026, 1, 1), TODAY, "week"),
        # The wrong way round, ahead of today, not a date, before anything was recorded.
        (own("2026-02-10", "2026-02-01"), date(2026, 2, 1), date(2026, 2, 10), "week"),
        (own("2026-02-10", "2030-01-01"), date(2026, 2, 10), TODAY, "week"),
        (own("31.02", ""), date(2026, 1, 1), TODAY, "week"),
        (own("0001-01-01", "0001-02-01"), date(2000, 1, 1), date(2000, 1, 1), "week"),
        (own("2010-01-01", "2026-03-01"), date(2023, 4, 1), date(2026, 3, 1), "month"),
    ],
)
def test_the_period(params: dict[str, str], first: date, last: date, by: str) -> None:
    q = ask(params, TODAY)
    assert (q.first, q.last, q.by) == (first, last, by)
    assert q.view == "chart"
    assert q.cut is (params.get("from") == "2010-01-01")


def test_the_season_begins_in_september() -> None:
    assert ask({"period": "season"}, date(2026, 8, 31)).first == date(2025, 9, 1)
    assert ask({"period": "season"}, date(2026, 9, 1)).first == date(2026, 9, 1)


def test_the_switches_keep_what_was_chosen() -> None:
    q: Query = ask({"period": "dates", "from": "2026-02-01", "to": "2026-02-10"}, TODAY)
    assert q.href("/x", view="calendar") == (
        "/x?view=calendar&period=dates&by=week&from=2026-02-01&to=2026-02-10"
    )
    assert q.href("/my?a=1", period="year") == "/my?a=1&view=chart&period=year"


def test_the_views(admin_client: TestClient, db: Session, seed: Seed) -> None:
    north = club(admin_client, "Північ")
    a = athlete(admin_client, "Видовий", north)
    profile = admin_client.get(f"/athletes/{a}").text
    assert "Відміток ще немає." in profile and 'data-attendance-picture="chart"' in profile
    for back in (0, 7, 14, 40):
        mark(db, seed, north, a, TODAY - timedelta(days=back), "absent" if back == 7 else "present")
    profile = admin_client.get(f"/athletes/{a}").text
    assert "Відвідано днів: 3 · 75%" in profile and "3 із 4 днів" in profile
    url = f"/attendance/athletes/{a}"
    piece = admin_client.get(url, headers={"HX-Request": "true"})
    assert "<html" not in piece.text and piece.headers["cache-control"] == "no-store"
    chart = admin_client.get(url).text
    assert "<html" in chart and chart.count('scope="row"') == 12 and "16.03–18.03" in chart
    months = admin_client.get(f"{url}?by=month").text
    assert re.findall(r">(\w+ 2026)</th>", months) == ["Березень 2026", "Лютий 2026", "Січень 2026"]
    days = admin_client.get(f"{url}?view=calendar").text
    marked = re.findall(r'data-attendance-day="([\d-]+)" data-status="(\w+)"', days)
    assert ("2026-03-18", "present") in marked and ("2026-03-11", "absent") in marked
    assert len(marked) == 4 and days.count("data-attendance-month=") == 2
    assert "відміток немає" in days  # January is one line
    own = f"{url}?period=dates&from=2025-01-01&to=2025-02-01"
    assert "За цей час відміток немає." in admin_client.get(own).text


def test_who_sees_it(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь")
    a = athlete(admin_client, "Чужий", south)
    for path in (f"/attendance/athletes/{a}", f"/api/v1/attendance/athletes/{a}"):
        assert coach_client.get(path).status_code == 404
    north = club(admin_client, "Північ", [seed.coach.id])
    b = athlete(admin_client, "Свій", north)
    assert coach_client.get(f"/attendance/athletes/{b}").status_code == 200
    assert set_level(admin_client, seed, "attendance", "none") == 204
    assert coach_client.get(f"/attendance/athletes/{b}").status_code == 403
    disable_module(admin_client, "attendance")
    assert admin_client.get(f"/attendance/athletes/{b}").status_code == 404


def test_the_cabinet_sees_the_same(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь")
    a = _athlete(admin_client, "Кабінетний", _born(20), south)
    other = _athlete(admin_client, "Сусід", _born(20), south)
    c = _join(app, _invite(admin_client, a, "self")["url"], "picture")
    assert "data-portal-attendance" not in c.get("/my/training").text
    mark(db, seed, south, a, TODAY, "present")
    mark(db, seed, south, a, TODAY - timedelta(days=1), "absent")
    mark(db, seed, south, other, TODAY, "excused")
    card = c.get("/my/training").text
    assert "1 із 2 днів" in card and f'href="/my/attendance?a={a}&amp;view=calendar' in card
    assert 'href="/attendance' not in card
    mine, staff = told(c, a, "/api/v1/my"), told(admin_client, a)
    assert mine == staff
    page = c.get(f"/my/attendance?a={a}&view=calendar&period=month").text
    assert "<html" in page and 'data-status="present"' in page
    # Another athlete's id shows the own one, never the other; the API says there is none.
    assert "Сусід" not in c.get(f"/my/attendance?a={other}").text
    assert c.get(f"/api/v1/my/athletes/{other}/attendance").status_code == 404
    assert c.get(f"/attendance/athletes/{a}").status_code == 403
    disable_module(admin_client, "attendance", "athlete")
    assert c.get("/my/attendance").status_code == 404
