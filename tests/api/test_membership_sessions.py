"""Trainings counted against a membership (task 2.1): the count follows the attendance
marks, the states and tabs, the screens, the rights, the reminders, the migration."""

from __future__ import annotations

import re
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import clock as club_clock
from app.core import migrate
from app.core.audit.service import bind_actor
from app.core.context import Actor, ClubContext
from app.core.i18n import get_translator
from app.core.models import Club, Role, User
from app.core.rbac.service import PermissionService
from app.modules.athletes.extensions import TrainingVisit
from app.modules.athletes.flags import athlete_flags
from app.modules.athletes.models import Athlete, MemberClub
from app.modules.attendance.models import AttendanceMark, AttendanceSession
from app.modules.attendance.seed import seed as seed_attendance
from app.modules.attendance.service import present_visits
from app.modules.membership import trainings
from app.modules.membership.jobs import daily_check
from app.modules.membership.models import Membership, MembershipPlan
from app.modules.membership.seed import seed as seed_membership
from app.modules.membership.trainings import Counted, allocate, has_sessions, usage_of
from app.modules.notifications import cabinet, delivery
from app.modules.notifications.models import Delivery
from tests.api.conftest_b import athlete, club, disable_module, enable_widgets, set_level
from tests.api.test_cabinet_reminders import _family, _mine, _now, _rule, _settings
from tests.api.test_portal import _athlete as portal_athlete
from tests.api.test_portal import _born, _invite, _join, _link
from tests.conftest import Seed, club_day, make_settings

API = "/api/v1/membership"
# The day of the test (the club's day, held for the whole run: ``tests/conftest.py``) and
# a membership term around it.
TODAY = club_day()
START = TODAY - timedelta(days=20)
END = TODAY + timedelta(days=20)


def _set_clock(monkeypatch: pytest.MonkeyPatch, day: date) -> None:
    """Make ``day`` today for the application: the club's clock is set to ten in the
    morning (UTC) of that day."""
    monkeypatch.setattr(
        club_clock, "_utcnow", lambda: datetime(day.year, day.month, day.day, 10, tzinfo=UTC)
    )


def _scan(db: Session) -> int:
    """One look at the reminder rules at ten in the morning of the test's day."""
    return delivery.daily_scan(db, "Europe/Kyiv", _now(day=TODAY), settings=_settings())


def _plan(client: TestClient, sessions: int | None = 8, name: str = "8 тренувань") -> str:
    body: dict[str, Any] = {"name": name, "price": "900", "duration_months": 1}
    if sessions is not None:
        body["sessions_count"] = sessions
    r = client.post(f"{API}/plans", json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _membership(client: TestClient, athlete_id: str, plan: str, **extra: Any) -> dict[str, Any]:
    body = {
        "athlete_id": athlete_id,
        "plan_id": plan,
        "start_date": START.isoformat(),
        "end_date": END.isoformat(),
        **extra,
    }
    r = client.post(API, json=body)
    assert r.status_code == 201, r.text
    return dict(r.json())


def _get(client: TestClient, membership_id: str) -> dict[str, Any]:
    r = client.get(f"{API}/{membership_id}")
    assert r.status_code == 200, r.text
    return dict(r.json())


def _numbers(client: TestClient, membership_id: str) -> tuple[Any, ...]:
    """(total, used, left, over) as the API tells them."""
    m = _get(client, membership_id)
    return (m["sessions_total"], m["sessions_used"], m["sessions_left"], m["sessions_over"])


def _train(
    client: TestClient, member_club: str, marks: dict[str, str], back: int = 0, hour: str = ""
) -> str:
    """Save the sheet of a training ``back`` days ago; saving it again re-opens it."""
    body: dict[str, Any] = {
        "member_club_id": member_club,
        "held_on": (TODAY - timedelta(days=back)).isoformat(),
        "marks": [{"athlete_id": a, "status": s} for a, s in marks.items()],
    }
    if hour:
        body["start_time"] = hour
    r = client.post("/api/v1/attendance/sessions", json=body)
    assert r.status_code in (200, 201), r.text
    return str(r.json()["id"])


def _attend(
    client: TestClient, member_club: str, athlete_id: str, times: int, first: int = 1
) -> None:
    """``times`` trainings on consecutive days, the latest ``first`` days ago."""
    for back in range(first, first + times):
        _train(client, member_club, {athlete_id: "present"}, back)


def _text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def _chips(client: TestClient, member_club: str, back: int = 0) -> dict[str, str]:
    """The chips of the sheet of the member club's training: text -> colour class."""
    day = (TODAY - timedelta(days=back)).isoformat()
    page = client.get("/attendance", params={"club": member_club, "date": day})
    assert page.status_code == 200, page.text
    found = re.findall(
        r'<span class="chip chip-(\w+)" title="([^"]*)" data-athlete-flag>(.*?)</span>',
        page.text,
        re.S,
    )
    return {_text(label): f"{color}|{title}" for color, title, label in found}


# ---- criterion 1: a new membership shows the plan's number ----------------------------------


def test_membership_takes_the_plans_number_and_shows_it(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Рахований", home)
    plan = _plan(admin_client)
    m = _membership(admin_client, a1, plan)
    assert (m["sessions_total"], m["sessions_before"]) == (8, 0)
    assert (m["sessions_used"], m["sessions_left"], m["sessions_over"]) == (0, 8, 0)
    assert m["status"] == "active"
    assert admin_client.get(f"{API}/plans").json()[0]["sessions_count"] == 8

    line = "8 тренувань: використано 0, залишилось 8"
    assert line in _text(admin_client.get(f"/membership/{m['id']}").text)
    assert line in _text(admin_client.get(f"/athletes/{a1}").text)
    listed = admin_client.get("/membership").text
    assert "Залишилось тренувань" in listed and "8 з 8" in _text(listed)
    assert (
        "Жодного тренування ще не використано." in admin_client.get(f"/membership/{m['id']}").text
    )

    # The number is the membership's own: the plan changed later does not change it.
    r = admin_client.patch(
        f"{API}/plans/{plan}",
        json={"name": "12 тренувань", "price": "900", "duration_months": 1, "sessions_count": 12},
    )
    assert r.status_code == 200, r.text
    assert _numbers(admin_client, m["id"])[0] == 8
    # A number of its own, given when it is issued.
    own = _membership(admin_client, athlete(admin_client, "Свій", home), plan, sessions_total=5)
    assert own["sessions_total"] == 5


# ---- criteria 2, 3: the count follows the marks ---------------------------------------------


def test_count_follows_the_marks(admin_client: TestClient, db: Session) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Ходить", home)
    a2 = athlete(admin_client, "Сусід", home)
    m = _membership(admin_client, a1, _plan(admin_client))["id"]
    other = _membership(admin_client, a2, _plan(admin_client, name="Ще 8"))["id"]

    sid = _train(admin_client, home, {a1: "present", a2: "absent"}, back=1)
    assert _numbers(admin_client, m) == (8, 1, 7, 0)
    assert _numbers(admin_client, other) == (8, 0, 8, 0)  # absent uses nothing
    page = _text(admin_client.get(f"/membership/{m}").text)
    assert "8 тренувань: використано 1, залишилось 7" in page
    assert "8 тренувань: використано 1, залишилось 7" in _text(
        admin_client.get(f"/athletes/{a1}").text
    )
    assert "7 з 8" in _text(admin_client.get("/membership").text)

    # Saving the same sheet again charges nothing twice.
    assert _train(admin_client, home, {a1: "present", a2: "absent"}, back=1) == sid
    assert _numbers(admin_client, m) == (8, 1, 7, 0)
    # Corrected: present -> absent -> excused -> present.
    _train(admin_client, home, {a1: "absent"}, back=1)
    assert _numbers(admin_client, m) == (8, 0, 8, 0)
    _train(admin_client, home, {a1: "excused"}, back=1)
    assert _numbers(admin_client, m) == (8, 0, 8, 0)
    _train(admin_client, home, {a1: "present"}, back=1)
    assert _numbers(admin_client, m) == (8, 1, 7, 0)

    # A deleted training gives the training back; restored from the trash, it is used again.
    assert admin_client.delete(f"/api/v1/attendance/sessions/{sid}").status_code == 204
    assert _numbers(admin_client, m) == (8, 0, 8, 0)
    r = admin_client.post(f"/api/v1/admin/trash/attendance_session/{sid}/restore")
    assert r.status_code == 204, r.text
    assert _numbers(admin_client, m) == (8, 1, 7, 0)

    # Nothing about the usage is stored: the row itself did not change.
    row = db.scalar(select(Membership).where(Membership.id == m))
    assert row is not None and (row.sessions_total, row.sessions_before) == (8, 0)


def test_marks_outside_the_term_are_not_counted(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Межа", home)
    m = _membership(
        admin_client,
        a1,
        _plan(admin_client),
        start_date=(TODAY - timedelta(days=5)).isoformat(),
        end_date=(TODAY - timedelta(days=2)).isoformat(),
    )["id"]
    _train(admin_client, home, {a1: "present"}, back=6)  # the day before it started
    _train(admin_client, home, {a1: "present"}, back=1)  # after its last day
    assert _numbers(admin_client, m) == (8, 0, 8, 0)
    _train(admin_client, home, {a1: "present"}, back=5)  # its first day
    _train(admin_client, home, {a1: "present"}, back=2)  # its last day
    assert _numbers(admin_client, m) == (8, 2, 6, 0)
    # The term moved: the marks are counted against the new one at once.
    r = admin_client.patch(
        f"{API}/{m}", json={"start_date": (TODAY - timedelta(days=6)).isoformat()}
    )
    assert r.status_code == 200 and r.json()["sessions_used"] == 3
    assert _get(admin_client, m)["status"] == "expired"  # by its date, whatever is left


# ---- criteria 4-6: few left, used up, over the limit -----------------------------------------


def test_low_used_up_and_over_the_limit(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Частий", home)
    spare = athlete(admin_client, "Запас", home)
    plan = _plan(admin_client)
    m = _membership(admin_client, a1, plan)["id"]
    _membership(admin_client, spare, plan)
    enable_widgets(admin_client, "membership_overview")

    def tab(name: str) -> set[str]:
        return {x["id"] for x in admin_client.get(API, params={"tab": name}).json()}

    def widget(name: str) -> str:
        html = admin_client.get("/").text
        row = re.search(rf'href="/membership\?tab={name}".*?</a>', html, re.S)
        assert row, name
        return re.findall(r"tabular-nums\">(\d+)<", row.group(0))[0]

    _attend(admin_client, home, a1, 5, first=3)
    assert _get(admin_client, m)["status"] == "active" and m in tab("active")
    assert _chips(admin_client, home) == {}

    # Two left: "expiring", in its tab and in the widget, amber on the sheet.
    _train(admin_client, home, {a1: "present"}, back=2)
    assert _numbers(admin_client, m) == (8, 6, 2, 0)
    assert _get(admin_client, m)["status"] == "expiring"
    assert m in tab("expiring") and m in tab("active") and m not in tab("used_up")
    assert widget("expiring") == "1" and widget("used_up") == "0"
    assert _chips(admin_client, home) == {"Залишилось 2 тренування": "amber|Використано 6 з 8."}
    _train(admin_client, home, {a1: "present"}, back=1)
    assert _chips(admin_client, home) == {"Залишилось 1 тренування": "amber|Використано 7 з 8."}
    assert "badge-warning" in admin_client.get(f"/membership/{m}").text

    # None left: "used up", out of the active ones, red on the sheet.
    _train(admin_client, home, {a1: "present"}, back=0, hour="10:00")
    assert _numbers(admin_client, m) == (8, 8, 0, 0)
    assert _get(admin_client, m)["status"] == "used_up"
    assert m in tab("used_up") and m not in tab("active") and m not in tab("expiring")
    assert m in tab("all")
    assert widget("used_up") == "1" and widget("expiring") == "0"
    page = admin_client.get(f"/membership/{m}").text
    assert "Вичерпаний" in page and "Понад абонемент" not in page
    assert _chips(admin_client, home) == {
        "Абонемент вичерпано": "red|Використано 8 з 8. Наступне тренування буде понад абонемент."
    }
    assert "Вичерпані" in admin_client.get("/membership").text
    assert admin_client.get("/membership", params={"tab": "used_up"}).status_code == 200

    # One more is saved without an error and shown as over the limit everywhere.
    _train(admin_client, home, {a1: "present"}, back=0, hour="19:00")
    assert _numbers(admin_client, m) == (8, 8, 0, 1)
    assert _get(admin_client, m)["status"] == "used_up"
    over = "Понад абонемент: 1 тренування"
    page = admin_client.get(f"/membership/{m}").text
    assert over in _text(page) and page.count("понад абонемент</span>") == 1
    assert over in _text(admin_client.get(f"/athletes/{a1}").text)
    assert over in _text(admin_client.get("/membership", params={"tab": "used_up"}).text)
    assert _chips(admin_client, home) == {"Понад абонемент": "red|Використано 9 з 8."}
    # The sheet of an earlier day says what is saved, without "over": that mark is not on it.
    assert list(_chips(admin_client, home, back=1)) == ["Абонемент вичерпано"]


# ---- criterion 7 and the membership by time only ---------------------------------------------


def test_two_overlapping_memberships_and_one_by_time(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Двічі", home)
    late = _membership(admin_client, a1, _plan(admin_client, 2, "Пізніший"))["id"]
    early = _membership(
        admin_client,
        a1,
        _plan(admin_client, 2, "Раніший"),
        end_date=(END - timedelta(days=5)).isoformat(),
        confirm=True,
    )["id"]
    # A membership by time only over the same days takes no part in the count.
    by_time = _membership(admin_client, a1, _plan(admin_client, None, "Місячний"), confirm=True)
    assert by_time["sessions_total"] is None and by_time["sessions_used"] is None

    _attend(admin_client, home, a1, 2, first=4)
    assert _numbers(admin_client, early) == (2, 2, 0, 0)  # the one that ends earlier first
    assert _numbers(admin_client, late) == (2, 0, 2, 0)
    _attend(admin_client, home, a1, 2, first=2)
    assert _numbers(admin_client, late) == (2, 2, 0, 0)  # then the next one
    _train(admin_client, home, {a1: "present"}, back=1)
    # Nobody has room: over the limit of the one that ends later (the current one).
    assert _numbers(admin_client, early) == (2, 2, 0, 0)
    assert _numbers(admin_client, late) == (2, 2, 0, 1)
    assert _numbers(admin_client, by_time["id"]) == (None, None, None, None)
    assert _get(admin_client, by_time["id"])["status"] == "active"
    # The row of the list is the one with the excess, although the one by time is valid.
    page = admin_client.get("/membership?tab=all").text
    assert "Понад абонемент: 1 тренування" in _text(page)
    # ...on a phone and a tablet too, where the column folds under the name and the plan.
    for copy in ("data-plan-phone", "data-ends-compact"):
        assert re.search(copy + r">.*?data-over-compact>Понад абонемент: 1 тренування<", page, re.S)

    # A deleted membership takes no trainings: they go to the one that is left.
    assert admin_client.delete(f"{API}/{early}").status_code == 204
    assert _numbers(admin_client, late) == (2, 2, 0, 3)
    assert admin_client.post(f"{API}/{early}/restore").json()["sessions_over"] == 0
    assert _numbers(admin_client, late) == (2, 2, 0, 1)


# ---- criterion 8: used before, and the number against what is used --------------------------


def test_used_before_and_the_number_cannot_go_below_the_used(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Раніше", home)
    plan = _plan(admin_client)
    m = _membership(admin_client, a1, plan, sessions_before=2)["id"]
    assert _numbers(admin_client, m) == (8, 2, 6, 0)
    _attend(admin_client, home, a1, 3)
    assert _numbers(admin_client, m) == (8, 5, 3, 0)
    page = admin_client.get(f"/membership/{m}").text
    assert "Використано раніше, до початку обліку: 2" in page

    r = admin_client.patch(f"{API}/{m}", json={"sessions_total": 4})
    assert r.status_code == 422, r.text
    assert r.json()["errors"] == {"sessions_total": "membership.error.sessions_below_used"}
    assert _numbers(admin_client, m) == (8, 5, 3, 0)
    # The same on the page: the text under the field, nothing saved.
    token = re.search(r'name="csrf_token" value="([^"]+)"', page)
    assert token
    form = {
        "csrf_token": token.group(1),
        "plan_id": plan,
        "sessions_total": "4",
        "sessions_before": "2",
    }
    form |= {"start_date": START.isoformat(), "end_date": END.isoformat(), "price": "900"}
    form["was"] = _get(admin_client, m)["seen"]
    r = admin_client.post(f"/membership/{m}", data=form, follow_redirects=False)
    assert r.status_code == 422
    assert "Кількість тренувань не може бути меншою, ніж уже використано." in r.text
    assert 'aria-invalid="true"' in r.text
    assert _numbers(admin_client, m) == (8, 5, 3, 0)

    # Down to exactly what is used is allowed: the membership is used up.
    r = admin_client.patch(f"{API}/{m}", json={"sessions_total": 5})
    assert r.status_code == 200 and r.json()["status"] == "used_up"
    # More used before than the membership has: the marks stay, they are over the limit.
    r = admin_client.patch(f"{API}/{m}", json={"sessions_before": 4})
    assert r.status_code == 200, r.text
    assert _numbers(admin_client, m) == (5, 5, 0, 2)

    for body, field, key in (
        ({"sessions_before": 6}, "sessions_before", "membership.error.sessions_before_over"),
        ({"sessions_before": -1}, "sessions_before", "membership.error.sessions_before"),
        ({"sessions_total": 0}, "sessions_total", "membership.error.sessions"),
        ({"sessions_total": 501}, "sessions_total", "membership.error.sessions"),
    ):
        r = admin_client.patch(f"{API}/{m}", json=body)
        assert r.status_code == 422 and r.json()["errors"] == {field: key}, body
    # "Used before" means nothing without a number of trainings.
    timed = _membership(
        admin_client, athlete(admin_client, "Час", home), _plan(admin_client, None, "М")
    )
    r = admin_client.patch(f"{API}/{timed['id']}", json={"sessions_before": 1})
    assert r.json()["errors"] == {"sessions_before": "membership.error.sessions_before_no_total"}
    # An emptied number goes back to the plan's.
    r = admin_client.patch(f"{API}/{m}", json={"sessions_total": None, "sessions_before": 0})
    assert r.status_code == 200 and r.json()["sessions_total"] == 8


def test_membership_by_time_stays_one_when_its_plan_gets_a_number(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    plan = _plan(admin_client, None, "Місячний")
    m = _membership(admin_client, athlete(admin_client, "Давній", home), plan)["id"]
    body = {"name": "Місячний", "price": "900", "duration_months": 1, "sessions_count": 8}
    assert admin_client.patch(f"{API}/plans/{plan}", json=body).status_code == 200
    assert _numbers(admin_client, m) == (None, None, None, None)

    # Saved for another reason, with the field left empty: still by time only.
    page = admin_client.get(f"/membership/{m}").text
    assert "Порожнє поле — без обліку тренувань." in page
    token = re.search(r'name="csrf_token" value="([^"]+)"', page)
    assert token
    form = {"csrf_token": token.group(1), "plan_id": plan, "note": "Оплата готівкою"}
    form |= {"start_date": START.isoformat(), "sessions_total": "", "sessions_before": ""}
    form["was"] = _get(admin_client, m)["seen"]
    r = admin_client.post(f"/membership/{m}", data=form, follow_redirects=False)
    assert r.status_code == 303, r.text
    got = _get(admin_client, m)
    assert (got["note"], got["sessions_total"]) == ("Оплата готівкою", None)
    assert (
        admin_client.patch(f"{API}/{m}", json={"sessions_total": None}).json()["sessions_total"]
        is None
    )
    # A number entered starts the count; a new membership of the plan gets the plan's.
    r = admin_client.patch(f"{API}/{m}", json={"sessions_total": 6})
    assert r.status_code == 200 and r.json()["sessions_left"] == 6
    new = _membership(admin_client, athlete(admin_client, "Новий", home), plan)
    assert new["sessions_total"] == 8


# ---- criterion 9: a club that does not count trainings looks as before ----------------------


def test_by_time_only_looks_as_before(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Часовий", home)
    m = _membership(admin_client, a1, _plan(admin_client, None, "Місячний"))
    enable_widgets(admin_client, "membership_overview")
    _attend(admin_client, home, a1, 3)

    got = _get(admin_client, m["id"])
    assert got["status"] == "active"
    assert [got[k] for k in got if k.startswith("sessions_")] == [None] * 5
    listed = admin_client.get("/membership").text
    assert "Залишилось тренувань" not in listed and "tab=used_up" not in listed
    assert "data-sessions-block" not in admin_client.get(f"/membership/{m['id']}").text
    assert "data-sessions-line" not in admin_client.get(f"/athletes/{a1}").text
    home_page = admin_client.get("/").text
    assert "tab=used_up" not in home_page and "Закінчуються за 7 днів" in home_page
    assert _chips(admin_client, home) == {}
    # The tab is not there to be asked for either: it falls back to the first one.
    assert admin_client.get("/membership", params={"tab": "used_up"}).status_code == 200
    assert [x["id"] for x in admin_client.get(API, params={"tab": "used_up"}).json()] == [m["id"]]

    # The first plan with a number of trainings brings the tab, the column and the row.
    _plan(admin_client)
    listed = admin_client.get("/membership").text
    assert "Залишилось тренувань" in listed and "tab=used_up" in listed
    assert "tab=used_up" in admin_client.get("/").text
    assert admin_client.get(API, params={"tab": "used_up"}).json() == []


# ---- criterion 17: renewing -------------------------------------------------------------------


def test_renew_takes_the_plans_number_with_nothing_used(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Продовжує", home)
    plan = _plan(admin_client, 3, "3 тренування")
    old = _membership(admin_client, a1, plan, sessions_total=5, sessions_before=1)
    page = admin_client.get("/membership/new", params={"renew": old["id"]})
    assert page.status_code == 200
    start = (END + timedelta(days=1)).isoformat()
    assert f'name="start_date" value="{start}"' in page.text
    assert re.search(r'name="sessions_total"[^>]*placeholder="3"[^>]*value=""', page.text)
    assert re.search(r'name="sessions_before"[^>]*value=""', page.text)

    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert token
    form = {"csrf_token": token.group(1), "athlete_id": a1, "plan_id": plan, "start_date": start}
    form |= {"sessions_total": "", "sessions_before": ""}
    r = admin_client.post("/membership/new", data=form, follow_redirects=False)
    assert r.status_code == 303, r.text
    new = _get(admin_client, r.headers["location"].rsplit("/", 1)[-1])
    assert (new["sessions_total"], new["sessions_before"], new["sessions_used"]) == (3, 0, 0)
    assert new["frozen"] is False

    hint = "новий починається з першого тренування понад абонемент"
    assert hint not in page.text

    # Used up before its last day, nothing over the limit: the next one is offered from
    # today, so that the trainings to come are taken from it. The form says why.
    _attend(admin_client, home, a1, 4, first=3)
    assert _get(admin_client, old["id"])["status"] == "used_up"
    page = admin_client.get("/membership/new", params={"renew": old["id"]})
    assert f'name="start_date" value="{TODAY.isoformat()}"' in page.text
    assert hint in page.text
    # With trainings over the limit: from the first of them (clubs take the excess off
    # the next membership).
    _attend(admin_client, home, a1, 2, first=1)
    assert _numbers(admin_client, old["id"]) == (5, 5, 0, 2)
    first_over = (TODAY - timedelta(days=2)).isoformat()
    page = admin_client.get("/membership/new", params={"renew": old["id"]})
    assert f'name="start_date" value="{first_over}"' in page.text and hint in page.text
    # Saved like that, the next membership is charged with the excess.
    form |= {"start_date": first_over, "csrf_token": token.group(1)}
    r = admin_client.post("/membership/new", data=form, follow_redirects=False)
    # The one issued above for the days after the old term shares days with this one:
    # the form names it and asks; saving again is the answer. The old membership,
    # used up, is not in the way.
    assert r.status_code == 422 and r.text.count('href="/membership/') >= 1
    assert (
        "data-overlap" in r.text
        and f'/membership/{old["id"]}"' not in r.text.split("data-overlap")[1].split("</ul>")[0]
    )
    answer = re.search(r'name="confirm" value="([0-9a-f]{32})"', r.text)
    assert answer
    form |= {"confirm": answer.group(1)}
    r = admin_client.post("/membership/new", data=form, follow_redirects=False)
    assert r.status_code == 303, r.text
    assert _numbers(admin_client, old["id"]) == (5, 5, 0, 0)
    assert _numbers(admin_client, r.headers["location"].rsplit("/", 1)[-1]) == (3, 2, 1, 0)


# ---- criterion 18, as far as markup shows it ------------------------------------------------


def test_tables_scroll_inside_their_card(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Вузький", home)
    m = _membership(admin_client, a1, _plan(admin_client))["id"]
    _attend(admin_client, home, a1, 2)
    admin_client.post(f"{API}/{m}/payments", json={"amount": "100"})
    for path in ("/membership", f"/membership/{m}", f"/athletes/{a1}"):
        html = admin_client.get(path).text
        tables = len(re.findall(r"<table\b", html))
        wrapped = len(
            re.findall(r'<div class="[^"]*(?:overflow-x-auto|table-scroll)[^"]*">\s*<table\b', html)
        )
        assert tables == wrapped, path
        assert not re.search(r'<table[^>]*class="[^"]*(?:min-w-|\bw-\[)', html), path
    # The list of used trainings opens by keyboard: a native details/summary.
    assert re.search(
        r"<details[^>]*data-sessions-list>\s*<summary", admin_client.get(f"/membership/{m}").text
    )


# ---- rights -------------------------------------------------------------------------------------


def test_propose_flow_for_the_number(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    a1 = athlete(admin_client, "Пропозиція", home)
    m = _membership(admin_client, a1, _plan(admin_client))["id"]
    _attend(admin_client, home, a1, 3)
    set_level(admin_client, seed, "membership", "read")
    assert coach_client.patch(f"{API}/{m}", json={"sessions_total": 10}).status_code == 403
    page = coach_client.get(f"/membership/{m}").text
    assert "8 тренувань: використано 3, залишилось 5" in _text(page)
    assert 'name="sessions_total"' not in page  # read only: no form

    set_level(admin_client, seed, "membership", "propose")
    assert (
        "Зміну буде надіслано адміністратору на погодження."
        in coach_client.get(f"/membership/{m}").text
    )
    # What is refused directly is refused as a proposal too.
    r = coach_client.patch(f"{API}/{m}", json={"sessions_total": 2})
    assert r.status_code == 422 and "sessions_total" in r.json()["errors"]
    r = coach_client.patch(f"{API}/{m}", json={"sessions_total": 12, "sessions_before": 1})
    assert r.status_code == 202, r.text
    assert _numbers(admin_client, m) == (8, 3, 5, 0)  # nothing changes until approval
    change = admin_client.get(f"/api/v1/changes/{r.json()['change_id']}").json()
    assert change["entity_type"] == "membership"
    assert change["payload"] == {"sessions_total": 12, "sessions_before": 1}
    shown = admin_client.get(f"/changes/{change['id']}").text
    assert "Кількість тренувань" in shown and "Використано раніше" in shown
    r = admin_client.post(f"/api/v1/changes/{change['id']}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    assert _numbers(admin_client, m) == (12, 4, 8, 0)

    set_level(admin_client, seed, "membership", "write")
    r = coach_client.patch(f"{API}/{m}", json={"sessions_total": 9})
    assert r.status_code == 200 and r.json()["sessions_left"] == 5


def test_coach_of_another_club_sees_neither_the_membership_nor_the_numbers(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    north = club(admin_client, "Північ", [seed.coach.id])
    south = club(admin_client, "Південь")
    plan = _plan(admin_client)
    mine = _membership(admin_client, athlete(admin_client, "Свій", north), plan)["id"]
    foreign_athlete = athlete(admin_client, "Чужий", south)
    foreign = _membership(admin_client, foreign_athlete, plan)["id"]
    _attend(admin_client, south, foreign_athlete, 7)
    for level in ("read", "write"):
        set_level(admin_client, seed, "membership", level)
        assert [x["id"] for x in coach_client.get(API).json()] == [mine]
        assert coach_client.get(API, params={"tab": "expiring"}).json() == []
        assert coach_client.get(f"{API}/{foreign}").status_code == 404
        assert coach_client.get(f"/membership/{foreign}").status_code == 404
        assert coach_client.get(f"{API}/athletes/{foreign_athlete}").status_code == 404
        listed = coach_client.get("/membership", params={"tab": "all"}).text
        assert "Чужий" not in listed and "1 з 8" not in _text(listed)
    assert coach_client.patch(f"{API}/{foreign}", json={"sessions_total": 20}).status_code == 404
    assert _numbers(admin_client, foreign) == (8, 7, 1, 0)
    # Without the right to read memberships there are no numbers at all.
    set_level(admin_client, seed, "membership", "none")
    assert coach_client.get(f"{API}/{mine}").status_code == 403
    assert coach_client.get(f"/membership/{mine}").status_code == 403


def test_list_of_trainings_needs_the_right_to_read_attendance(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    north = club(admin_client, "Північ", [seed.coach.id])
    south = club(admin_client, "Південь")
    a1 = athlete(admin_client, "Перейшов", south)
    m = _membership(admin_client, a1, _plan(admin_client))["id"]
    old = _train(admin_client, south, {a1: "present"}, back=3)
    # The athlete moved to the coach's member club and trained there too.
    r = admin_client.patch(f"/api/v1/athletes/{a1}", json={"member_club": north})
    assert r.status_code == 200, r.text
    new = _train(admin_client, north, {a1: "present"}, back=1)
    set_level(admin_client, seed, "membership", "read")

    # The numbers are the membership's: whoever reads memberships sees them.
    set_level(admin_client, seed, "attendance", "none")
    page = coach_client.get(f"/membership/{m}").text
    assert "8 тренувань: використано 2, залишилось 6" in _text(page)
    assert "data-sessions-list" not in page and "/attendance/sessions/" not in page
    assert _numbers(coach_client, m) == (8, 2, 6, 0)

    # With attendance: the list; a training of a member club that is not the coach's is
    # a date without a link.
    set_level(admin_client, seed, "attendance", "read")
    page = coach_client.get(f"/membership/{m}").text
    assert "data-sessions-list" in page
    assert f'href="/attendance/sessions/{new}"' in page
    assert f"/attendance/sessions/{old}" not in page and "Південь" not in page
    assert (TODAY - timedelta(days=3)).strftime("%d.%m.%Y") in page
    admin_page = admin_client.get(f"/membership/{m}").text
    assert f'href="/attendance/sessions/{old}"' in admin_page and "Південь" in admin_page

    # Attendance switched off for coaches: the numbers stay, the list goes.
    disable_module(admin_client, "attendance", "coach")
    page = coach_client.get(f"/membership/{m}").text
    assert "використано 2" in page and "data-sessions-list" not in page


def test_chips_on_the_sheet_follow_the_rights(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    a1 = athlete(admin_client, "Останнє", home)
    _membership(admin_client, a1, _plan(admin_client, 3, "3 тренування"))
    _attend(admin_client, home, a1, 2)
    set_level(admin_client, seed, "attendance", "write")
    assert _chips(coach_client, home) == {}  # no right to read memberships: no chip
    set_level(admin_client, seed, "membership", "read")
    assert list(_chips(coach_client, home)) == ["Залишилось 1 тренування"]
    # The coach marks presence anyway, also beyond the number.
    for hour in ("10:00", "12:00"):
        body = {"member_club_id": home, "held_on": TODAY.isoformat(), "start_time": hour}
        body["marks"] = [{"athlete_id": a1, "status": "present"}]  # type: ignore[assignment]
        assert coach_client.post("/api/v1/attendance/sessions", json=body).status_code == 201
    assert list(_chips(coach_client, home)) == ["Понад абонемент"]

    # The chips are for the sheet of a training only, not for other lists of athletes.
    actor = Actor(seed.admin.id, "admin", seed.club.id, Role.ADMIN)
    ctx = ClubContext(club_id=seed.club.id, actor=actor)
    args = (db, ctx, PermissionService(db, actor), [a1], get_translator("uk"), TODAY)
    assert athlete_flags(*args) == {}
    assert [f.color for f in athlete_flags(*args, training=True)[a1]] == ["red"]


def test_cabinet_shows_only_the_own_numbers(app: FastAPI, admin_client: TestClient) -> None:
    south = club(admin_client, "Південь")
    own = portal_athlete(admin_client, "Власний", _born(20), south)
    other = portal_athlete(admin_client, "Сусідній", _born(21), south)
    plan = _plan(admin_client)
    m = _membership(admin_client, own, plan)["id"]
    foreign = _membership(admin_client, other, _plan(admin_client, 12, "12 тренувань"))["id"]
    cabinet = _join(app, _invite(admin_client, own, "self")["url"], "counted")
    assert "Залишилось 8 з 8" in _text(cabinet.get("/my/payment").text)

    _attend(admin_client, south, own, 1)
    _attend(admin_client, south, other, 5)
    page = cabinet.get("/my/payment").text
    assert "Залишилось 7 з 8" in _text(page)
    assert "з 12" not in _text(page) and "Сусідній" not in page
    assert "/membership" not in page and "/attendance" not in page  # no links, no list
    # The staff pages and the API stay closed, the own membership included.
    for path in (f"/membership/{m}", f"/membership/{foreign}", "/membership"):
        assert cabinet.get(path, follow_redirects=False).status_code in (303, 403, 404), path
    for path in (f"{API}/{m}", f"{API}/{foreign}", API, f"{API}/athletes/{own}"):
        assert cabinet.get(path).status_code in (403, 404), path

    _attend(admin_client, south, own, 8, first=2)
    page = _text(cabinet.get("/my/payment").text)
    assert "Вичерпаний" in page and "Залишилось 0 з 8" in page
    assert "Понад абонемент: 1 тренування" in page


# ---- the attendance module is off -----------------------------------------------------------


def test_attendance_off_nothing_is_counted(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Безобліку", home)
    m = _membership(admin_client, a1, _plan(admin_client, 2, "2 тренування"), sessions_before=1)[
        "id"
    ]
    _attend(admin_client, home, a1, 3)
    assert _get(admin_client, m)["status"] == "used_up"

    disable_module(admin_client, "attendance")
    got = _get(admin_client, m)
    assert (got["sessions_total"], got["sessions_before"]) == (2, 1)
    assert (got["sessions_used"], got["sessions_left"], got["sessions_over"]) == (None, None, None)
    assert got["status"] == "active"  # by its date only
    note = "Модуль «Відвідуваність» вимкнено, тому використані тренування не рахуються."
    page = admin_client.get(f"/membership/{m}").text
    assert note in page and "data-sessions-line>2 тренування<" in page
    assert "data-sessions-list" not in page
    assert note in admin_client.get(f"/athletes/{a1}").text
    assert admin_client.get("/membership").status_code == 200
    assert admin_client.get(API, params={"tab": "used_up"}).json() == []
    # The number can still be changed, down to what was used before.
    assert admin_client.patch(f"{API}/{m}", json={"sessions_total": 1}).status_code == 200


# ---- reports ------------------------------------------------------------------------------------


def test_report_columns_filter_and_csv(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    plan = _plan(admin_client, 3, "3 тренування")
    spent = athlete(admin_client, "Вичерпав", home)
    fresh = athlete(admin_client, "Почав", home)
    timed = athlete(admin_client, "Часовий", home)
    _membership(admin_client, spent, plan)
    _membership(admin_client, fresh, plan, sessions_before=1)
    _membership(admin_client, timed, _plan(admin_client, None, "Місячний"))
    _attend(admin_client, home, spent, 4)
    columns = ["membership_status", "membership_sessions", "membership_sessions_used"]
    body: dict[str, Any] = {
        "dataset": "athletes",
        "filters": {},
        "columns": ["last_name", *columns, "membership_sessions_left"],
    }
    rows = {
        r["cells"][0]: r["cells"][1:]
        for r in admin_client.post("/api/v1/reports/run", json=body).json()["rows"]
    }
    assert rows["Вичерпав"] == ["Вичерпаний", "3", "4", "0"]  # used: what was attended
    assert rows["Почав"] == ["Закінчується", "3", "1", "2"]  # two left
    assert rows["Часовий"] == ["Активний", "", "", ""]
    body["filters"] = {"membership_state": "used_up"}
    got = admin_client.post("/api/v1/reports/run", json=body).json()["rows"]
    assert [r["cells"][0] for r in got] == ["Вичерпав"]
    for state, expected in (("active", ["Часовий"]), ("expiring", ["Почав"])):
        body["filters"] = {"membership_state": state}
        got = admin_client.post("/api/v1/reports/run", json=body).json()["rows"]
        assert [r["cells"][0] for r in got] == expected, state

    params = [("ds", "athletes"), ("c", "last_name"), *(("c", c) for c in columns)]
    csv = admin_client.get("/reports/export.csv", params=params).content.decode("utf-8-sig")
    lines = csv.splitlines()
    assert lines[0].count(";") == 3 and "Абонемент: використано тренувань" in lines[0]
    assert any(line.startswith("Вичерпав;Вичерпаний;3;4") for line in lines), lines


# ---- reminders -----------------------------------------------------------------------------------


def _mark(db: Session, seed: Seed, member_club: str, athlete_id: str, back: int) -> None:
    session = AttendanceSession(
        club_id=seed.club.id, member_club_id=member_club, held_on=TODAY - timedelta(days=back)
    )
    session.marks.append(AttendanceMark(club_id=seed.club.id, athlete_id=athlete_id))
    db.add(session)
    db.commit()


def _current(db: Session, athlete_id: str) -> str:
    found = db.scalar(select(Membership.id).where(Membership.athlete_id == athlete_id))
    assert found is not None
    return str(found)


def test_reminder_when_two_are_left_and_when_used_up(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _parent, first, second, user = _family(app, admin_client, db)
    hall = club(admin_client, "Зал")
    plan = _plan(admin_client, 4, "4 тренування")
    _membership(admin_client, first, plan)
    _membership(admin_client, second, _plan(admin_client, None, "Місячний"))
    _rule(db, seed, user_ids=[seed.admin.id])
    # A club often has two rules of the kind (a week and a day before the last day): the
    # trainings are told once all the same, not once per rule.
    _rule(db, seed, user_ids=[seed.admin.id], days_before=1, name="Rule 2")

    _mark(db, seed, hall, first, 3)
    assert _scan(db) == 0  # three left, twenty days to go: nothing to tell
    _mark(db, seed, hall, first, 2)
    assert _scan(db) == 2  # the administrator and the parent, about the first child only
    staff, mine = _mine(db, seed.admin), _mine(db, user)
    assert [d.title for d in staff] == ["🎫 В абонементі закінчуються тренування: Перша Оля"]
    assert [d.body for d in staff] == ["4 тренування: залишилось 2 тренування"]
    assert [(d.kind, d.athlete_id) for d in mine] == [("my.membership_expiring", first)]
    assert mine[0].title == "Оля: 🎫 В абонементі закінчуються тренування"
    assert mine[0].body == "Абонемент «4 тренування»: залишилось 2 тренування"
    assert mine[0].link == f"/my/payment?a={mine[0].athlete_id}"
    # Once: neither a second look nor the next training ("one left") repeats it.
    assert _scan(db) == 0
    _mark(db, seed, hall, first, 1)
    assert _scan(db) == 0

    # Used up is told once as well, and going over the limit adds nothing.
    _mark(db, seed, hall, first, 0)
    assert _scan(db) == 2
    assert _mine(db, seed.admin)[-1].title == "🎫 Абонемент вичерпано: Перша Оля"
    assert _mine(db, seed.admin)[-1].body == "4 тренування: усі тренування використано"
    assert _mine(db, user)[-1].title == "Оля: 🎫 Абонемент вичерпано"
    assert "усі тренування використано" in _mine(db, user)[-1].body
    _mark(db, seed, hall, first, 0)
    assert _scan(db) == 0
    assert len(db.scalars(select(Delivery)).all()) == 4

    # A sheet somebody forgot is saved later: the day the last training was used moves
    # back, a mark is over the limit now, and nobody is told a second time.
    _mark(db, seed, hall, first, 6)
    assert _numbers(admin_client, _current(db, first)) == (4, 4, 0, 2)
    assert _scan(db) == 0
    # The number is raised: the membership can run low again, and that is news.
    r = admin_client.patch(f"{API}/{_current(db, first)}", json={"sessions_total": 8})
    assert r.status_code == 200 and r.json()["sessions_left"] == 2
    assert _scan(db) == 2
    assert _mine(db, user)[-1].body == "Абонемент «4 тренування»: залишилось 2 тренування"
    assert _scan(db) == 0


def test_used_up_membership_is_not_also_reported_by_its_date(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    hall = club(admin_client, "Зал")
    ends = (TODAY + timedelta(days=3)).isoformat()
    plan = _plan(admin_client, 1, "Разове")
    spent = athlete(admin_client, "Вичерпав", hall)
    going = athlete(admin_client, "Ходить", hall)
    _membership(admin_client, spent, plan, end_date=ends)
    _membership(admin_client, going, _plan(admin_client, 8, "8 тренувань"), end_date=ends)
    _mark(db, seed, hall, spent, 1)
    # The daily job announces the end of a term seven days ahead: not of a used-up one.
    assert daily_check(db, TODAY - timedelta(days=4)) == 1
    _rule(db, seed, user_ids=[seed.admin.id], to_cabinets=False)  # three days before
    _scan(db)
    titles = sorted(d.title for d in _mine(db, seed.admin))
    assert titles == [
        "🎫 Абонемент вичерпано: Вичерпав Тест",
        "🎫 Абонемент закінчується: Ходить Тест",
    ]


# ---- demo data and the migration ---------------------------------------------------------------


def test_demo_data_has_every_state_of_the_count(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім")
    for i in range(8):
        athlete(
            admin_client,
            f"Демо{i}",
            home,
            [admin_client.get("/api/v1/disciplines").json()[0]["id"]],
        )
    actor = Actor(seed.admin.id, "seed", seed.club.id, Role.ADMIN)
    bind_actor(db, actor)
    ctx = ClubContext(club_id=seed.club.id, actor=actor)
    seed_attendance(db, ctx, 8)
    seed_membership(db, ctx, 8)
    db.commit()

    plans = db.scalars(
        select(MembershipPlan).where(MembershipPlan.sessions_count.is_not(None))
    ).all()
    assert [p.sessions_count for p in plans] == [8]
    counted = db.scalars(select(Membership).where(Membership.sessions_total.is_not(None))).all()
    usage = usage_of(db, seed.club.id, counted)
    states = {
        "left" if u.left > 2 else "low" if u.left else "over" if u.over else "used_up"
        for u in usage.values()
    }
    assert {"left", "low", "used_up"} <= states
    # With demo attendance there is a training over the limit as well.
    visited = db.scalars(
        select(AttendanceMark.id).where(AttendanceMark.status == "present")
    ).first()
    assert visited is None or "over" in states
    assert admin_client.get("/membership", params={"tab": "used_up"}).status_code == 200


def test_migration_copies_the_plans_number(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    path = Path(str(cfg.get_main_option("sqlalchemy.url")).removeprefix("sqlite:///"))
    command.upgrade(cfg, "membership_0001")
    now = "2026-01-01 00:00:00"
    with sqlite3.connect(path) as c:
        c.execute(
            "INSERT INTO club (id, name, slug, settings, created_at, updated_at)"
            " VALUES ('C1', 'Club', 'club', '{}', ?, ?)",
            (now, now),
        )
        c.execute(
            "INSERT INTO athlete (id, club_id, first_name, last_name, birth_date, status,"
            " consent_given, search_text, sort_name, created_at, updated_at)"
            " VALUES ('A1', 'C1', 'Ivan', 'Bilyk', '2000-01-01', 'active', 0, 'x', 'x', ?, ?)",
            (now, now),
        )
        for plan, months, sessions in (("P8", 1, 8), ("PT", 1, None)):
            c.execute(
                "INSERT INTO membership_plan (id, club_id, name, price, currency, duration_months,"
                " sessions_count, is_active, sort_order, created_at, updated_at)"
                " VALUES (?, 'C1', ?, 900, 'UAH', ?, ?, 1, 1, ?, ?)",
                (plan, plan, months, sessions, now, now),
            )
        for mid, plan, deleted in (("M8", "P8", None), ("MT", "PT", None), ("MD", "P8", now)):
            c.execute(
                "INSERT INTO membership (id, club_id, athlete_id, plan_id, start_date, end_date,"
                " price, currency, frozen, created_at, updated_at, deleted_at)"
                " VALUES (?, 'C1', 'A1', ?, '2026-01-01', '2026-01-31', 900, 'UAH', 0, ?, ?, ?)",
                (mid, plan, now, now, deleted),
            )

    command.upgrade(cfg, "heads")

    with sqlite3.connect(path) as c:
        rows = dict(
            (mid, (total, before))
            for mid, total, before in c.execute(
                "SELECT id, sessions_total, sessions_before FROM membership"
            )
        )
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    # The plan's number, nothing used before; a deleted one too (it may be restored).
    assert rows == {"M8": (8, 0), "MT": (None, 0), "MD": (8, 0)}


# ---- follow-up of the review ---------------------------------------------------------------------


def test_the_application_and_the_test_share_one_day(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The clock of this file: midnight passing changes the answers of the application
    only when the test says so."""
    home = club(admin_client, "Дім")
    m = _membership(
        admin_client,
        athlete(admin_client, "Північ", home),
        _plan(admin_client, None, "Місячний"),
        end_date=TODAY.isoformat(),
    )["id"]
    tomorrow = TODAY + timedelta(days=1)
    sheet = {"member_club_id": home, "held_on": tomorrow.isoformat(), "marks": []}
    assert _get(admin_client, m)["status"] == "expiring"  # its last day is today
    assert admin_client.post("/api/v1/attendance/sessions", json=sheet).status_code == 422
    _set_clock(monkeypatch, tomorrow)
    assert _get(admin_client, m)["status"] == "expired"
    assert admin_client.post("/api/v1/attendance/sessions", json=sheet).status_code == 201


def test_a_fresh_short_pass_is_not_running_out(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Пробний", home)
    enable_widgets(admin_client, "membership_overview")
    m = _membership(admin_client, a1, _plan(admin_client, 2, "2 тренування"))["id"]

    def expiring() -> list[str]:
        return [x["id"] for x in admin_client.get(API, params={"tab": "expiring"}).json()]

    def widget() -> str:
        row = re.search(
            r'href="/membership\?tab=expiring".*?</a>', admin_client.get("/").text, re.S
        )
        assert row
        return re.findall(r"tabular-nums\">(\d+)<", row.group(0))[0]

    # Issued today for two trainings: active, in no "expiring" list, no chip, no amber.
    assert _get(admin_client, m)["status"] == "active"
    assert expiring() == [] and widget() == "0" and _chips(admin_client, home) == {}
    page = admin_client.get("/membership").text
    assert "font-semibold text-amber-700" not in page and "data-sessions-low" not in page
    # Once somebody trained on it, one left is "expiring" everywhere.
    _train(admin_client, home, {a1: "present"}, back=1)
    assert _get(admin_client, m)["status"] == "expiring"
    assert expiring() == [m] and widget() == "1"
    assert list(_chips(admin_client, home)) == ["Залишилось 1 тренування"]
    page = admin_client.get("/membership").text
    assert "font-semibold text-amber-700" in page
    assert "data-sessions-low>залишилось мало<" in page  # not the colour alone (audit A18)
    # One action a row (audit D20): the debt first, the renewal once it is paid; the plan
    # name opens the membership.
    assert f'href="/membership/{m}" data-open' in page and f"renew={m}" not in page
    # On a phone the folded columns still tell the sessions, the state and the debt.
    assert re.search(r"data-plan-phone>.*?1 з 2 · залишилось мало<", page, re.S)
    assert re.search(r"data-status-phone>.*?Закінчується.*?data-debt-phone>Борг: 900", page, re.S)
    assert admin_client.post(f"{API}/{m}/payments", json={"amount": "900"}).status_code == 201
    page = admin_client.get("/membership").text
    assert f'renew={m}" aria-label="Продовжити абонемент: Пробний Тест" data-renew' in page
    # Paid and running: nothing to pay or renew, the row opens the membership.
    a2 = athlete(admin_client, "Сплачений", home)
    m2 = _membership(admin_client, a2, _plan(admin_client, None, "Без ліку"))["id"]
    assert admin_client.post(f"{API}/{m2}/payments", json={"amount": "900"}).status_code == 201
    assert _get(admin_client, m2)["status"] == "active"
    page = admin_client.get("/membership").text
    row = next(r for r in re.findall(r"<tr>(.*?)</tr>", page, re.S) if f"/athletes/{a2}" in r)
    action = re.search(r"data-row-action>(.*?)</div>", row, re.S)
    assert action
    links = re.findall(r"<a [^>]*>", action.group(1))
    assert f'href="/membership/{m2}" aria-label="Відкрити абонемент: Сплачений Тест"' in links[0]
    assert "data-open-row" in links[0]
    # Only the opened row of a phone adds the way to the person; a wide screen has one action.
    assert len(links) == 2 and "sm:hidden" in links[1] and f'href="/athletes/{a2}"' in links[1]
    assert "<button" not in action.group(1) and "data-renew" not in action.group(1)


def test_old_news_is_not_told_to_whoever_appears_later(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    hall = club(admin_client, "Зал")
    plan = _plan(admin_client, 2, "2 тренування")
    stale = portal_athlete(admin_client, "Давній", _born(10))
    fresh = portal_athlete(admin_client, "Свіжий", _born(11))
    _membership(admin_client, stale, plan)
    _membership(admin_client, fresh, plan)
    for back in (13, 12):  # used up twelve days ago
        _mark(db, seed, hall, stale, back)
    assert _get(admin_client, _current(db, stale))["status"] == "used_up"

    # A new rule, a new address on it, the cabinets switch, a parent's new account:
    # nobody is told what happened twelve days ago.
    rule = _rule(db, seed, user_ids=[seed.admin.id], to_cabinets=False)
    assert _scan(db) == 0
    rule.emails = ["late@example.com"]
    db.commit()
    assert _scan(db) == 0
    rule.to_cabinets = True
    db.commit()
    parent = _join(app, _invite(admin_client, stale, "parent")["url"], "lateparent")
    assert "Вичерпаний" in parent.get("/my/payment").text  # the cabinet itself shows it
    assert _scan(db) == 0
    assert cabinet.reach_today(db, rule, TODAY) == 0  # "Сьогодні отримають: 0"
    assert db.scalars(select(Delivery)).all() == []

    # A pass first used a while after it was issued, yesterday: that is news, and the
    # form's "today N will get it" counts exactly the account that will.
    _link(admin_client, fresh, user_id=_user_id(db, "lateparent"), relation="parent")
    _mark(db, seed, hall, fresh, 1)
    assert cabinet.reach_today(db, rule, TODAY) == 1
    assert _scan(db) == 3  # the administrator, the address, the parent
    told = db.scalars(select(Delivery)).all()
    assert {d.athlete_id for d in told if d.athlete_id} == {fresh}
    assert all("Свіжий" in d.title or d.athlete_id == fresh for d in told)
    # Three days later it is old news too.
    db.execute(Delivery.__table__.delete())
    db.commit()
    later = _now(day=TODAY + timedelta(days=trainings.FRESH_DAYS))
    assert delivery.daily_scan(db, "Europe/Kyiv", later, settings=_settings()) == 0


def _user_id(db: Session, username: str) -> str:
    found = db.scalar(select(User.id).where(User.username == username))
    assert found is not None
    return str(found)


# ---- what a count reads --------------------------------------------------------------------------


class _Asked:
    """Stands in for ``athlete.training_visits`` and remembers what was asked for."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[tuple[set[str], date, date]] = []
        real = trainings.training_visits

        def visits(
            session: Session, club_id: str, ids: list[str], first: date, last: date
        ) -> list[TrainingVisit] | None:
            self.calls.append((set(ids), first, last))
            return real(session, club_id, ids, first, last)

        monkeypatch.setattr(trainings, "training_visits", visits)


def _whole_history(db: Session, club_id: str, membership_id: str) -> tuple[int, int]:
    """(within the number, over it) for a membership, counted the long way: every
    membership of the athlete against every mark the athlete ever had."""
    asked = db.get(Membership, membership_id)
    assert asked is not None
    rows = db.scalars(
        select(Membership).where(
            Membership.athlete_id == asked.athlete_id,
            Membership.deleted_at.is_(None),
            Membership.sessions_total.is_not(None),
        )
    ).all()
    pool = [
        Counted(
            m.id, m.start_date, m.end_date, m.sessions_total or 0, m.sessions_before, m.created_at
        )
        for m in rows
    ]
    marks = present_visits(db, club_id, [asked.athlete_id], date(2000, 1, 1), date(2100, 1, 1))
    taken = allocate(pool, marks)[membership_id]
    return sum(1 for x in taken if not x.over), sum(1 for x in taken if x.over)


def test_a_count_reads_only_the_days_that_matter(
    admin_client: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = club(admin_client, "Дім")
    plan = _plan(admin_client)
    regular = athlete(admin_client, "Постійний", home)
    gone = athlete(admin_client, "Зниклий", home)
    years_ago = TODAY - timedelta(days=3 * 365)

    def issue(athlete_id: str, start: date, days: int, **extra: Any) -> str:
        end = (start + timedelta(days=days)).isoformat()
        return str(
            _membership(
                admin_client, athlete_id, plan, start_date=start.isoformat(), end_date=end, **extra
            )["id"]
        )

    old = issue(regular, years_ago, 30, sessions_total=2)
    current = issue(regular, START, 40)
    last_of_gone = issue(gone, years_ago + timedelta(days=200), 30)
    for back in (3 * 365 - 1, 3 * 365 - 2, 3 * 365 - 3, 2, 1):
        _train(admin_client, home, {regular: "present"}, back)
    _train(admin_client, home, {gone: "present"}, 3 * 365 - 201)

    # One membership asked about: the attendance of its own term, not of three years.
    asked = _Asked(monkeypatch)
    assert _numbers(admin_client, current) == (8, 2, 6, 0)
    assert asked.calls == [({regular}, START, START + timedelta(days=40))]
    # The old one, asked about itself, reads its own month.
    asked.calls.clear()
    assert _numbers(admin_client, old) == (2, 2, 0, 1)
    assert asked.calls == [({regular}, years_ago, years_ago + timedelta(days=30))]

    # A membership that overlaps the one asked about is read with it, and so is one that
    # only overlaps that one: they may share trainings.
    bridge = issue(regular, START - timedelta(days=10), 15, sessions_total=1, confirm=True)
    before = issue(regular, START - timedelta(days=40), 32, sessions_total=1, confirm=True)
    _train(admin_client, home, {regular: "present"}, 35)
    _train(admin_client, home, {regular: "present"}, 25)
    asked.calls.clear()
    assert _numbers(admin_client, current) == (8, 2, 6, 0)
    assert asked.calls == [({regular}, START - timedelta(days=40), START + timedelta(days=40))]

    # A page of memberships: an athlete whose last membership is years old is read for
    # those days only, and does not make everybody else's years be read.
    asked.calls.clear()
    listed = {x["id"]: x for x in admin_client.get(API, params={"tab": "all"}).json()}
    assert set(listed) == {current, last_of_gone}
    first, last = years_ago + timedelta(days=200), years_ago + timedelta(days=230)
    assert sorted(asked.calls, key=lambda c: c[1]) == [
        ({gone}, first, last),
        ({regular}, START - timedelta(days=40), START + timedelta(days=40)),
    ]
    # And the numbers are those of the whole history.
    for mid in (old, current, bridge, before, last_of_gone):
        got = _get(admin_client, mid)
        within = got["sessions_used"] - got["sessions_before"]
        assert (within, got["sessions_over"]) == _whole_history(db, seed.club.id, mid), mid
    assert (listed[current]["sessions_used"], listed[last_of_gone]["sessions_used"]) == (2, 1)


def test_reminder_rules_of_one_scan_share_the_count(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    _parent, first, _second, user = _family(app, admin_client, db)
    hall = club(admin_client, "Зал")
    _membership(admin_client, first, _plan(admin_client, 2, "2 тренування"))
    _mark(db, seed, hall, first, 1)
    for days in (7, 3, 1):  # three rules of the kind, all for the cabinets too
        _rule(db, seed, user_ids=[seed.admin.id], days_before=days, name=f"Rule {days}")
    asked = _Asked(monkeypatch)
    assert _scan(db) == 2  # told once, to the administrator and to the parent
    assert len(asked.calls) == 1  # counted once for the three rules and their cabinets
    assert [d.kind for d in _mine(db, user)] == ["my.membership_expiring"]
    # A rule for other athletes counts for itself.
    _rule(db, seed, user_ids=[seed.admin.id], member_club_id=hall, name="Hall only")
    asked.calls.clear()
    assert _scan(db) == 0
    assert len(asked.calls) == 1  # the three share it again; the hall's rule has nobody


# ---- the list of used trainings and switched-off member clubs --------------------------------


def test_trainings_of_a_switched_off_member_club_keep_their_link(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    closed = club(admin_client, "Закритий", [seed.coach.id])
    other = club(admin_client, "Чужий")
    a1 = athlete(admin_client, "Мандрівник", closed)
    m = _membership(admin_client, a1, _plan(admin_client))["id"]
    mine = _train(admin_client, closed, {a1: "present"}, back=2)
    admin_client.patch(f"/api/v1/athletes/{a1}", json={"member_club": other})
    foreign = _train(admin_client, other, {a1: "present"}, back=1)
    admin_client.patch(f"/api/v1/athletes/{a1}", json={"member_club": closed})
    for row in db.scalars(select(MemberClub).where(MemberClub.id.in_([closed, other]))):
        row.is_active = False
    db.commit()

    # The administrator: every training with its label and link, switched off or not.
    page = admin_client.get(f"/membership/{m}").text
    for sid, label in ((mine, "Закритий"), (foreign, "Чужий")):
        assert f'href="/attendance/sessions/{sid}"' in page and label in page
        assert admin_client.get(f"/attendance/sessions/{sid}").status_code == 200
    # The coach: the trainings of the coach's own member clubs, the others by date only.
    set_level(admin_client, seed, "membership", "read")
    set_level(admin_client, seed, "attendance", "read")
    page = coach_client.get(f"/membership/{m}").text
    assert f'href="/attendance/sessions/{mine}"' in page and "Закритий" in page
    assert coach_client.get(f"/attendance/sessions/{mine}").status_code == 200
    assert f"/attendance/sessions/{foreign}" not in page and "Чужий" not in page
    assert (TODAY - timedelta(days=1)).strftime("%d.%m.%Y") in page


# ---- cases the review asked for --------------------------------------------------------------


def test_two_valid_memberships_make_one_chip(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Подвійний", home)
    _membership(admin_client, a1, _plan(admin_client, 3, "Перший"), end_date=TODAY.isoformat())
    _membership(admin_client, a1, _plan(admin_client, 3, "Другий"), confirm=True)
    _attend(admin_client, home, a1, 2, first=2)
    assert _chips(admin_client, home) == {}  # one left on the first, three on the second
    _attend(admin_client, home, a1, 2, first=4)
    # Both together: six trainings, four used, two left.
    assert _chips(admin_client, home) == {"Залишилось 2 тренування": "amber|Використано 4 з 6."}
    _train(admin_client, home, {a1: "present"}, back=1)
    _train(admin_client, home, {a1: "present"}, back=0)
    assert _chips(admin_client, home) == {
        "Абонемент вичерпано": "red|Використано 6 з 6. Наступне тренування буде понад абонемент."
    }
    _train(admin_client, home, {a1: "present"}, back=0, hour="20:00")
    assert _chips(admin_client, home) == {"Понад абонемент": "red|Використано 7 з 6."}
    # The chip is about the day: yesterday's sheet has no visit over the limit.
    assert list(_chips(admin_client, home, back=1)) == ["Абонемент вичерпано"]
    # Tomorrow only the second membership is valid: the chip speaks of it alone.
    assert _chips(admin_client, home, back=-1) == {
        "Абонемент вичерпано": "red|Використано 3 з 3. Наступне тренування буде понад абонемент."
    }


def test_two_trainings_of_one_day_the_later_one_is_over_the_limit(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Двічі на день", home)
    m = _membership(admin_client, a1, _plan(admin_client, 2, "2 тренування"))["id"]
    # The evening sheet is saved first, the morning one after it.
    evening = _train(admin_client, home, {a1: "present"}, back=1, hour="19:00")
    morning = _train(admin_client, home, {a1: "present"}, back=1, hour="08:00")
    assert morning != evening
    _train(admin_client, home, {a1: "present"}, back=3)
    row = db.get(Membership, m)
    assert row is not None
    taken = usage_of(db, seed.club.id, [row])[m].taken
    assert [(x.visit.training_id, x.over) for x in taken][1:] == [(morning, False), (evening, True)]
    page = admin_client.get(f"/membership/{m}").text
    start = page.index("data-sessions-list")
    rows = re.findall(r"<li[^>]*>(.*?)</li>", page[start : page.index("</details>", start)], re.S)
    marked = [("понад абонемент" in r, "19:00" in r, "08:00" in r) for r in rows]
    assert marked == [(False, False, False), (False, False, True), (True, True, False)]
    # Both sheets of that day carry the chip: it is about the day, not about one sheet.
    for sid in (morning, evening):
        sheet = admin_client.get("/attendance", params={"session": sid})
        assert sheet.status_code == 200 and "Понад абонемент" in sheet.text


def test_a_frozen_membership_is_not_charged_for_its_frozen_days(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Заморожений", home)
    m = _membership(admin_client, a1, _plan(admin_client, 3, "3 тренування"))["id"]
    _attend(admin_client, home, a1, 2)
    r = admin_client.post(f"{API}/{m}/freezes", json={"start_date": TODAY.isoformat()})
    assert r.status_code == 201, r.text
    assert _numbers(admin_client, m) == (3, 2, 1, 0)
    assert _get(admin_client, m)["status"] == "frozen"  # frozen wins over "one left"
    assert _chips(admin_client, home) == {
        "Абонемент заморожено": "sky|Тренування в дні заморожування не зменшують залишок."
    }
    _rule(db, seed, user_ids=[seed.admin.id], to_cabinets=False)
    assert _scan(db) == 0  # a frozen membership is not announced
    # The mark of a frozen day is saved and charged to nobody, not even over the limit.
    _train(admin_client, home, {a1: "present"}, back=0)
    _train(admin_client, home, {a1: "present"}, back=0, hour="20:00")
    assert _numbers(admin_client, m) == (3, 2, 1, 0)
    assert _get(admin_client, m)["status"] == "frozen"
    assert _scan(db) == 0


def test_approval_is_refused_when_the_count_changed_meanwhile(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    a1 = athlete(admin_client, "Поки чекали", home)
    m = _membership(admin_client, a1, _plan(admin_client))["id"]
    _attend(admin_client, home, a1, 3, first=3)
    set_level(admin_client, seed, "membership", "propose")
    r = coach_client.patch(f"{API}/{m}", json={"sessions_total": 4})
    assert r.status_code == 202, r.text
    change = r.json()["change_id"]
    # Two more trainings before the administrator looks: five are used, four is too few.
    _attend(admin_client, home, a1, 2, first=1)
    r = admin_client.post(f"/api/v1/changes/{change}/approve", json={"note": ""})
    assert r.status_code == 422, r.text
    assert "membership.error.sessions_below_used" in r.text
    assert _numbers(admin_client, m) == (8, 5, 3, 0)
    assert admin_client.get(f"/api/v1/changes/{change}").json()["status"] == "pending"
    # One mark corrected away: now it fits, and the same request can be approved.
    _train(admin_client, home, {a1: "absent"}, back=1)
    r = admin_client.post(f"/api/v1/changes/{change}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    assert _numbers(admin_client, m) == (4, 4, 0, 0)


def test_more_than_five_hundred_athletes(admin_client: TestClient, db: Session, seed: Seed) -> None:
    home = club(admin_client, "Дім")
    plan = _plan(admin_client, 3, "3 тренування")
    cid, many = seed.club.id, 520
    athletes = [
        Athlete(
            club_id=cid,
            member_club_id=home,
            first_name="Тест",
            last_name=f"Багато{i:03d}",
            birth_date=date(2000, 1, 1),
            sort_name=f"багато{i:03d}",
        )
        for i in range(many)
    ]
    db.add_all(athletes)
    db.flush()
    memberships = [
        Membership(
            club_id=cid,
            athlete_id=a.id,
            plan_id=plan,
            start_date=START,
            end_date=END,
            price=900,
            sessions_total=3,
            sessions_before=1,
        )
        for a in athletes
    ]
    db.add_all(memberships)
    training = AttendanceSession(club_id=cid, member_club_id=home, held_on=TODAY)
    training.marks = [AttendanceMark(club_id=cid, athlete_id=a.id) for a in athletes]
    db.add(training)
    db.commit()

    usage = usage_of(db, cid, memberships)
    assert len(usage) == many and {(u.used, u.left, u.over) for u in usage.values()} == {(2, 1, 0)}
    listed = admin_client.get("/membership", params={"tab": "expiring", "page": "all"}).text
    cells = re.findall(r"data-sessions-cell>(.*?)</td>", listed, re.S)
    assert len(cells) == many and all("1 з 3" in _text(c) for c in cells)
    actor = Actor(seed.admin.id, "admin", cid, Role.ADMIN)
    flags = athlete_flags(
        db,
        ClubContext(club_id=cid, actor=actor),
        PermissionService(db, actor),
        [a.id for a in athletes],
        get_translator("uk"),
        TODAY,
        training=True,
    )
    assert len(flags) == many and {f[0].color for f in flags.values()} == {"amber"}


def test_another_club_of_the_installation_is_not_counted(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Наш", home)
    m = _membership(admin_client, a1, _plan(admin_client))["id"]
    _train(admin_client, home, {a1: "present"}, back=1)

    other = Club(name="Other Club", slug="other-club")
    db.add(other)
    db.flush()
    assert not has_sessions(db, other.id) and has_sessions(db, seed.club.id)
    hall = MemberClub(club_id=other.id, name="Their hall")
    theirs = Athlete(
        club_id=other.id, first_name="Their", last_name="Athlete", birth_date=date(2000, 1, 1)
    )
    their_plan = MembershipPlan(club_id=other.id, name="Their 2", price=1, sessions_count=2)
    db.add_all([hall, theirs, their_plan])
    db.flush()
    term = {"start_date": START, "end_date": END, "price": 1}
    their_m = Membership(
        club_id=other.id, athlete_id=theirs.id, plan_id=their_plan.id, sessions_total=2, **term
    )
    # Rows that should not exist, as a careless import could leave them: the other
    # club's training marks our athlete, and it holds a membership in our athlete's name.
    stray = Membership(
        club_id=other.id, athlete_id=a1, plan_id=their_plan.id, sessions_total=1, **term
    )
    training = AttendanceSession(club_id=other.id, member_club_id=hall.id, held_on=TODAY)
    training.marks = [
        AttendanceMark(club_id=other.id, athlete_id=theirs.id),
        AttendanceMark(club_id=other.id, athlete_id=a1),
    ]
    db.add_all([their_m, stray, training])
    db.commit()

    # Ours: one training, the one of our club; the stray membership takes nothing of it.
    assert _numbers(admin_client, m) == (8, 1, 7, 0)
    ours = db.get(Membership, m)
    assert ours is not None
    assert [x.visit.member_club_id for x in usage_of(db, seed.club.id, [ours])[m].taken] == [home]
    # Theirs: their own training only.
    got = usage_of(db, other.id, [their_m])[their_m.id]
    assert (got.used, got.left) == (1, 1)
    assert [x.visit.member_club_id for x in got.taken] == [hall.id]
    # Our administrator sees nothing of the other club.
    assert admin_client.get(f"{API}/{their_m.id}").status_code == 404
    assert [x["id"] for x in admin_client.get(API, params={"tab": "all"}).json()] == [m]
    assert has_sessions(db, other.id)
