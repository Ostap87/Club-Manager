"""Trainings counted against a membership (task 2.1): the count follows the attendance
marks, the states and tabs, the screens, the rights, the reminders, the migration."""

from __future__ import annotations

import re
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from alembic import command
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import migrate
from app.core.audit.service import bind_actor
from app.core.context import Actor, ClubContext
from app.core.i18n import get_translator
from app.core.models import Role
from app.core.rbac.service import PermissionService
from app.modules.athletes.flags import athlete_flags
from app.modules.attendance.models import AttendanceMark, AttendanceSession
from app.modules.attendance.seed import seed as seed_attendance
from app.modules.membership.jobs import daily_check
from app.modules.membership.models import Membership, MembershipPlan
from app.modules.membership.seed import seed as seed_membership
from app.modules.membership.trainings import usage_of
from app.modules.notifications.models import Delivery
from tests.api.conftest_b import athlete, club, disable_module, enable_widgets, set_level
from tests.api.test_cabinet_reminders import _family, _mine, _rule, _scan
from tests.api.test_portal import _athlete as portal_athlete
from tests.api.test_portal import _born, _invite, _join
from tests.conftest import Seed, make_settings

TODAY = date.today()
START = TODAY - timedelta(days=20)
END = TODAY + timedelta(days=20)
API = "/api/v1/membership"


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
    )["id"]
    # A membership by time only over the same days takes no part in the count.
    by_time = _membership(admin_client, a1, _plan(admin_client, None, "Місячний"))
    assert by_time["sessions_total"] is None and by_time["sessions_used"] is None

    _attend(admin_client, home, a1, 2, first=4)
    assert _numbers(admin_client, early) == (2, 2, 0, 0)  # the one that ends earlier first
    assert _numbers(admin_client, late) == (2, 0, 2, 0)
    _attend(admin_client, home, a1, 2, first=2)
    assert _numbers(admin_client, late) == (2, 2, 0, 0)  # then the next one
    _train(admin_client, home, {a1: "present"}, back=1)
    assert _numbers(admin_client, early) == (2, 2, 0, 1)  # nobody has room: over the limit
    assert _numbers(admin_client, late) == (2, 2, 0, 0)
    assert _numbers(admin_client, by_time["id"]) == (None, None, None, None)
    assert _get(admin_client, by_time["id"])["status"] == "active"

    # A deleted membership takes no trainings: they go to the one that is left.
    assert admin_client.delete(f"{API}/{early}").status_code == 204
    assert _numbers(admin_client, late) == (2, 2, 0, 3)
    assert admin_client.post(f"{API}/{early}/restore").json()["sessions_over"] == 1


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

    # Used up before its last day: the next one is offered from today, so that the
    # trainings to come are taken from it.
    _attend(admin_client, home, a1, 4)
    assert _get(admin_client, old["id"])["status"] == "used_up"
    page = admin_client.get("/membership/new", params={"renew": old["id"]})
    assert f'name="start_date" value="{TODAY.isoformat()}"' in page.text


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
        wrapped = len(re.findall(r'<div class="[^"]*overflow-x-auto[^"]*">\s*<table\b', html))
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
    assert "Залишилось 8 з 8" in _text(cabinet.get("/my").text)

    _attend(admin_client, south, own, 1)
    _attend(admin_client, south, other, 5)
    page = cabinet.get("/my").text
    assert "Залишилось 7 з 8" in _text(page)
    assert "з 12" not in _text(page) and "Сусідній" not in page
    assert "/membership" not in page and "/attendance" not in page  # no links, no list
    # The staff pages and the API stay closed, the own membership included.
    for path in (f"/membership/{m}", f"/membership/{foreign}", "/membership"):
        assert cabinet.get(path, follow_redirects=False).status_code in (303, 403, 404), path
    for path in (f"{API}/{m}", f"{API}/{foreign}", API, f"{API}/athletes/{own}"):
        assert cabinet.get(path).status_code in (403, 404), path

    _attend(admin_client, south, own, 8, first=2)
    page = _text(cabinet.get("/my").text)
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

    _mark(db, seed, hall, first, 5)
    assert _scan(db) == 0  # three left, twenty days to go: nothing to tell
    _mark(db, seed, hall, first, 4)
    assert _scan(db) == 2  # the administrator and the parent, about the first child only
    staff, mine = _mine(db, seed.admin), _mine(db, user)
    assert [d.title for d in staff] == ["🎫 В абонементі закінчуються тренування: Перша Оля"]
    assert [d.body for d in staff] == ["4 тренування: залишилось 2 тренування"]
    assert [(d.kind, d.athlete_id) for d in mine] == [("my.membership_expiring", first)]
    assert mine[0].title == "Оля: 🎫 В абонементі закінчуються тренування"
    assert mine[0].body == "Абонемент «4 тренування»: залишилось 2 тренування"
    assert mine[0].link == "/my"
    # Once: neither a second look nor the next training ("one left") repeats it.
    assert _scan(db) == 0
    _mark(db, seed, hall, first, 3)
    assert _scan(db) == 0

    # Used up is told once as well, and going over the limit adds nothing.
    _mark(db, seed, hall, first, 2)
    assert _scan(db) == 2
    assert _mine(db, seed.admin)[-1].title == "🎫 Абонемент вичерпано: Перша Оля"
    assert _mine(db, seed.admin)[-1].body == "4 тренування: усі тренування використано"
    assert _mine(db, user)[-1].title == "Оля: 🎫 Абонемент вичерпано"
    assert "усі тренування використано" in _mine(db, user)[-1].body
    _mark(db, seed, hall, first, 1)
    assert _scan(db) == 0
    assert len(db.scalars(select(Delivery)).all()) == 4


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
