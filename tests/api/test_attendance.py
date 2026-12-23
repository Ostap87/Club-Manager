"""Attendance module: recording and re-opening sessions, coach scope, delete rules,
propose/approve for past sessions, report columns and filter, module toggle."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.events.bus import bus
from app.core.models import AuditLog
from app.modules.attendance.events import AttendanceRecorded
from tests.api.conftest_b import athlete, club, disable_module, discipline, nav_hrefs, set_level
from tests.conftest import Seed, club_day

TODAY = club_day()


def _session(
    client: TestClient,
    member_club: str,
    marks: dict[str, str],
    *,
    day: date = TODAY,
    disc: str | None = None,
    expect: int = 201,
) -> dict[str, Any]:
    body = {
        "member_club_id": member_club,
        "held_on": day.isoformat(),
        "discipline_id": disc,
        "marks": [{"athlete_id": a, "status": s} for a, s in marks.items()],
    }
    r = client.post("/api/v1/attendance/sessions", json=body)
    assert r.status_code == expect, r.text
    return dict(r.json())


def test_session_with_start_time_is_audited(admin_client: TestClient, db: Session) -> None:
    """Regression: the core audit serialiser cannot encode ``time`` values."""
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Ранковий", home)
    body = {
        "member_club_id": home,
        "held_on": TODAY.isoformat(),
        "start_time": "18:30",
        "marks": [{"athlete_id": a1, "status": "present"}],
    }
    r = admin_client.post("/api/v1/attendance/sessions", json=body)
    assert r.status_code == 201, r.text
    assert r.json()["start_time"] == "18:30:00"
    changes = db.scalars(
        select(AuditLog.changes).where(
            AuditLog.entity_type == "attendance_session", AuditLog.entity_id == r.json()["id"]
        )
    ).all()
    assert any(c and c.get("start_time") == [None, "18:30"] for c in changes)


def test_record_and_reopen_session(admin_client: TestClient, db: Session) -> None:
    events: list[AttendanceRecorded] = []
    bus.subscribe(AttendanceRecorded, events.append)
    home = club(admin_client, "Дім")
    disc = discipline(admin_client)
    a1 = athlete(admin_client, "Перший", home, [disc])
    a2 = athlete(admin_client, "Другий", home, [disc])
    other_disc = athlete(admin_client, "Інший", home, [discipline(admin_client, 1)])

    roster = admin_client.get(
        "/api/v1/attendance/roster", params={"member_club_id": home, "discipline_id": disc}
    ).json()
    assert {a["id"] for a in roster["athletes"]} == {a1, a2}
    assert other_disc not in {a["id"] for a in roster["athletes"]}

    s = _session(admin_client, home, {a1: "present", a2: "absent"}, disc=disc)
    assert (s["present"], s["absent"]) == (1, 1)
    # Same club + date + discipline re-opens the existing session.
    again = _session(admin_client, home, {a2: "excused"}, disc=disc, expect=200)
    assert again["id"] == s["id"]
    assert (again["present"], again["absent"], again["excused"]) == (1, 0, 1)

    r = admin_client.patch(f"/api/v1/attendance/sessions/{s['id']}", json={"note": "Спаринги"})
    assert r.status_code == 200, r.text
    assert r.json()["note"] == "Спаринги"
    assert r.json()["excused"] == 1  # marks kept

    listed = admin_client.get(
        "/api/v1/attendance/sessions",
        params={"club": home, "from": TODAY.isoformat(), "to": TODAY.isoformat()},
    ).json()
    assert [x["id"] for x in listed] == [s["id"]]

    # Field-level audit of the marks and the event after commit.
    rows = db.scalars(
        select(AuditLog).where(
            AuditLog.entity_type == "attendance_session", AuditLog.entity_id == s["id"]
        )
    ).all()
    assert {r.action for r in rows} >= {"create", "update"}
    assert any((r.changes or {}).get(f"marks.{a2}") == ["absent", "excused"] for r in rows)
    assert events and events[-1].session_id == s["id"]
    assert events[-1].present_ids == (a1,)

    stats = admin_client.get(f"/api/v1/attendance/athletes/{a1}").json()
    assert stats["present"] == 1
    assert stats["pct"] == 100
    assert stats["last_visit"] == TODAY.isoformat()


def test_validation(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    away = club(admin_client, "Гості")
    a1 = athlete(admin_client, "Свій", home)
    stranger = athlete(admin_client, "Чужий", away)
    r = admin_client.post(
        "/api/v1/attendance/sessions",
        json={"member_club_id": home, "held_on": (TODAY + timedelta(days=1)).isoformat()},
    )
    assert r.status_code == 422
    assert r.json()["errors"]["held_on"] == "attendance.error.future"
    r = admin_client.post(
        "/api/v1/attendance/sessions",
        json={
            "member_club_id": home,
            "held_on": TODAY.isoformat(),
            "marks": [{"athlete_id": stranger, "status": "present"}],
        },
    )
    assert r.status_code == 422
    assert r.json()["errors"]["marks"] == "attendance.error.athlete"
    assert _session(admin_client, home, {a1: "present"})["present"] == 1


def test_coach_sees_only_own_clubs(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    north = club(admin_client, "Північ", [seed.coach.id])
    south = club(admin_client, "Південь")
    n = _session(admin_client, north, {athlete(admin_client, "Пн", north): "present"})
    s = _session(admin_client, south, {athlete(admin_client, "Пд", south): "present"})

    assert coach_client.get("/api/v1/attendance/sessions").status_code == 403
    set_level(admin_client, seed, "attendance", "read")
    assert [x["id"] for x in coach_client.get("/api/v1/attendance/sessions").json()] == [n["id"]]
    assert coach_client.get(f"/api/v1/attendance/sessions/{s['id']}").status_code == 404
    r = coach_client.get("/api/v1/attendance/roster", params={"member_club_id": south})
    assert r.status_code == 404
    # Read level cannot write.
    r = coach_client.post(
        "/api/v1/attendance/sessions",
        json={"member_club_id": north, "held_on": TODAY.isoformat()},
    )
    assert r.status_code == 403
    # Write level, but a foreign club is rejected.
    set_level(admin_client, seed, "attendance", "write")
    r = coach_client.post(
        "/api/v1/attendance/sessions",
        json={"member_club_id": south, "held_on": TODAY.isoformat()},
    )
    assert r.status_code == 422
    assert r.json()["errors"]["member_club_id"] == "attendance.error.club"


def test_coach_without_club_sees_nothing(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім")
    _session(admin_client, home, {athlete(admin_client, "Пн", home): "present"})
    set_level(admin_client, seed, "attendance", "write")
    assert coach_client.get("/api/v1/attendance/sessions").json() == []
    page = coach_client.get("/attendance/day")
    assert page.status_code == 200
    assert "Вам не призначено жодного клубу" in page.text


def test_coach_cannot_delete(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    s = _session(admin_client, home, {athlete(admin_client, "Пн", home): "present"})
    set_level(admin_client, seed, "attendance", "write")
    assert coach_client.delete(f"/api/v1/attendance/sessions/{s['id']}").status_code == 403
    r = coach_client.post(f"/attendance/sessions/{s['id']}/delete", follow_redirects=False)
    assert r.status_code == 403
    assert admin_client.delete(f"/api/v1/attendance/sessions/{s['id']}").status_code == 204
    assert admin_client.get("/api/v1/attendance/sessions").json() == []
    r = admin_client.post(f"/api/v1/attendance/sessions/{s['id']}/restore")
    assert r.status_code == 200
    assert r.json()["deleted"] is False


def test_propose_past_session_then_approve(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    a1 = athlete(admin_client, "Пн", home)
    set_level(admin_client, seed, "attendance", "propose")
    # Today's marking is routine and applies directly...
    today = _session(coach_client, home, {a1: "present"})
    assert today["present"] == 1
    # ...a past session becomes a change request with a before/after diff.
    yesterday = TODAY - timedelta(days=1)
    proposal = _session(coach_client, home, {a1: "excused"}, day=yesterday, expect=202)
    assert len(admin_client.get("/api/v1/attendance/sessions").json()) == 1
    r = admin_client.post(f"/api/v1/changes/{proposal['change_id']}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    sessions = admin_client.get(
        "/api/v1/attendance/sessions",
        params={"from": yesterday.isoformat(), "to": yesterday.isoformat()},
    ).json()
    assert len(sessions) == 1
    assert sessions[0]["excused"] == 1

    # Editing the (now past) session again is proposed too.
    r = coach_client.patch(
        f"/api/v1/attendance/sessions/{sessions[0]['id']}",
        json={"marks": [{"athlete_id": a1, "status": "present"}]},
    )
    assert r.status_code == 202, r.text
    change = admin_client.get(f"/api/v1/changes/{r.json()['change_id']}").json()
    assert change["entity_type"] == "attendance_session"


def test_report_columns_filter_and_csv(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    regular = athlete(admin_client, "Регулярний", home)
    athlete(admin_client, "Зниклий", home)
    _session(admin_client, home, {regular: "present"}, day=TODAY - timedelta(days=2))
    body = {
        "dataset": "athletes",
        "filters": {},
        "columns": ["last_name", "attendance_visits_30", "attendance_last_visit"],
    }
    rows = admin_client.post("/api/v1/reports/run", json=body).json()["rows"]
    cells = {r["cells"][0]: r["cells"][1:] for r in rows}
    assert cells["Регулярний"] == ["1", (TODAY - timedelta(days=2)).strftime("%d.%m.%Y")]
    assert cells["Зниклий"] == ["0", ""]

    body["filters"] = {"attendance_no_visits": "30"}
    rows = admin_client.post("/api/v1/reports/run", json=body).json()["rows"]
    assert [r["cells"][0] for r in rows] == ["Зниклий"]

    r = admin_client.get(
        "/reports/export.csv",
        params=[("ds", "athletes"), ("c", "last_name"), ("c", "attendance_visits_30")],
    )
    assert r.status_code == 200, r.text
    assert "Візитів за 30 днів" in r.content.decode("utf-8-sig")


def test_web_pages_and_a_tap(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Веб", home)
    page = admin_client.get("/attendance", params={"club": home})
    assert page.status_code == 200
    assert "Веб" in page.text
    assert 'aria-pressed="true"' not in page.text  # nobody is present until marked
    assert admin_client.get("/api/v1/attendance/sessions").json() == []
    form = {"club": home, "date": TODAY.isoformat(), "athlete_id": a1, "status": "present"}
    r = admin_client.post("/attendance/mark", data=form, headers={"HX-Request": "true"})
    assert r.status_code == 200, r.text
    assert 'data-status="present"' in r.text and "<html" not in r.text
    sid = admin_client.get("/api/v1/attendance/sessions").json()[0]["id"]
    assert admin_client.get(f"/attendance/sessions/{sid}").status_code == 200
    listed = admin_client.get("/attendance/sessions")
    assert listed.status_code == 200
    # Every row's link says which training it opens, not only "Відкрити".
    when = f"{TODAY.strftime('%d.%m.%Y')}, Дім"
    assert (
        f'href="/attendance/sessions/{sid}" aria-label="Відкрити тренування {when}"' in listed.text
    )
    profile = admin_client.get(f"/athletes/{a1}")
    assert "sec-attendance" in profile.text
    assert "attendance_overview" in nav_hrefs(admin_client) or "w-attendance_overview" in nav_hrefs(
        admin_client
    )


def test_module_disabled(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Пн", home)
    assert 'href="/attendance"' in nav_hrefs(admin_client)
    disable_module(admin_client, "attendance")
    assert admin_client.get("/api/v1/attendance/sessions").status_code == 404
    assert admin_client.get("/attendance").status_code == 404
    html = nav_hrefs(admin_client)
    assert 'href="/attendance"' not in html
    assert "w-attendance_overview" not in html
    assert "sec-attendance" not in admin_client.get(f"/athletes/{a1}").text
    cols = {
        c["key"]
        for ds in admin_client.get("/api/v1/reports/datasets").json()
        for c in ds["columns"]
    }
    assert "attendance_visits_30" not in cols
