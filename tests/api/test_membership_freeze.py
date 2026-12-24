"""Freeze periods of a membership (task 2.2): the term they give, the count of trainings,
the states, the club switch, the rights, the cabinet, the reminders, the trash, the
migration. The club's clock is set by every test: "today" is 10.03.2026 unless a test
moves it. The membership of the design: 01.03 - 20.03.2026."""

from __future__ import annotations

import importlib.util
import re
import sqlite3
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core import clock, migrate
from app.core.audit.service import bind_actor
from app.core.context import Actor, ClubContext
from app.core.db import utcnow
from app.core.events.bus import bus
from app.core.models import AuditLog, ChangeRequest, Role
from app.modules.attendance.seed import seed as seed_attendance
from app.modules.membership import domain
from app.modules.membership.events import MembershipExpiring
from app.modules.membership.jobs import daily_check
from app.modules.membership.models import Membership, MembershipFreeze
from app.modules.membership.seed import seed as seed_membership
from app.modules.notifications import delivery
from tests.api.conftest_b import athlete, club, enable_widgets, set_level
from tests.api.test_cabinet_reminders import _mine, _now, _rule, _settings, _user
from tests.api.test_portal import _athlete as portal_athlete
from tests.api.test_portal import _born, _invite, _join
from tests.conftest import Seed, make_settings

API = "/api/v1/membership"
OPTIONS = "/api/v1/admin/options"
ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "app/modules/membership/migrations/membership_0003_freeze.py"
OFF_TEXT = "Заморожування абонементів у клубі вимкнено."
OFF = {"_": "membership.error.freeze_off"}


def d(day: int, month: int = 3) -> date:
    return date(2026, month, day)


TODAY = d(10)
START, END = d(1), d(20)


def _at(monkeypatch: pytest.MonkeyPatch, day: date) -> None:
    """It is ``day`` in the club (noon by its clock)."""
    monkeypatch.setattr(
        clock, "_utcnow", lambda: datetime(day.year, day.month, day.day, 10, tzinfo=UTC)
    )


@pytest.fixture(autouse=True)
def today(monkeypatch: pytest.MonkeyPatch) -> Iterator[date]:
    _at(monkeypatch, TODAY)
    yield TODAY


def _plan(client: TestClient, sessions: int | None = None, name: str = "Місячний") -> str:
    body: dict[str, Any] = {"name": name, "price": "900", "duration_months": 1}
    if sessions is not None:
        body["sessions_count"] = sessions
    r = client.post(f"{API}/plans", json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _membership(client: TestClient, athlete_id: str, plan: str, **extra: Any) -> str:
    body = {"athlete_id": athlete_id, "plan_id": plan}
    body |= {"start_date": START.isoformat(), "end_date": END.isoformat(), **extra}
    r = client.post(API, json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _get(client: TestClient, membership_id: str) -> dict[str, Any]:
    r = client.get(f"{API}/{membership_id}")
    assert r.status_code == 200, r.text
    return dict(r.json())


def _term(client: TestClient, membership_id: str) -> tuple[str, str, int]:
    """(state, the last day, frozen days) as the API tells them."""
    m = _get(client, membership_id)
    return m["status"], m["effective_end_date"], m["frozen_days"]


def _freeze(
    client: TestClient,
    membership_id: str,
    start: date | None,
    end: date | None = None,
    reason: str | None = None,
    expect: int = 201,
) -> dict[str, Any]:
    body: dict[str, Any] = {}
    if start is not None:
        body["start_date"] = start.isoformat()
    if end is not None:
        body["end_date"] = end.isoformat()
    if reason is not None:
        body["reason"] = reason
    r = client.post(f"{API}/{membership_id}/freezes", json=body)
    assert r.status_code == expect, r.text
    return dict(r.json())


def _periods(client: TestClient, membership_id: str) -> list[tuple[str, str | None]]:
    return [(f["start_date"], f["end_date"]) for f in _get(client, membership_id)["freezes"]]


def _train(
    client: TestClient, member_club: str, marks: dict[str, str], on: date, hour: str = ""
) -> str:
    body: dict[str, Any] = {
        "member_club_id": member_club,
        "held_on": on.isoformat(),
        "marks": [{"athlete_id": a, "status": s} for a, s in marks.items()],
    }
    if hour:
        body["start_time"] = hour
    r = client.post("/api/v1/attendance/sessions", json=body)
    assert r.status_code in (200, 201), r.text
    return str(r.json()["id"])


def _numbers(client: TestClient, membership_id: str) -> tuple[Any, ...]:
    m = _get(client, membership_id)
    return (m["sessions_total"], m["sessions_used"], m["sessions_left"], m["sessions_over"])


def _used_days(client: TestClient, membership_id: str) -> list[str]:
    """The days in the list of used trainings on the membership's page."""
    page = client.get(f"/membership/{membership_id}").text
    start = page.index("data-sessions-list")
    block = page[start : page.index("</details>", start)]
    return re.findall(r"(\d\d\.\d\d)\.2026", block)


def _text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def _chips(client: TestClient, member_club: str, on: date) -> dict[str, str]:
    page = client.get("/attendance", params={"club": member_club, "date": on.isoformat()})
    assert page.status_code == 200, page.text
    found = re.findall(
        r'<span class="chip chip-(\w+)" title="([^"]*)" data-athlete-flag>(.*?)</span>',
        page.text,
        re.S,
    )
    return {_text(label): color for color, _title, label in found}


def _switch(client: TestClient, on: bool, expect: int = 200) -> None:
    r = client.put(OPTIONS, json={"key": "membership.freeze", "value": on})
    assert r.status_code == expect, r.text


def _trash(client: TestClient) -> list[dict[str, Any]]:
    r = client.get("/api/v1/admin/trash", params={"kind": "membership_freeze"})
    assert r.status_code == 200, r.text
    return list(r.json()["items"])


def _scan(db: Session, day: date) -> int:
    return delivery.daily_scan(db, "Europe/Kyiv", _now(day=day), settings=_settings())


# ---- criterion 11: a freeze makes the term longer, on every screen ---------------------------


def test_a_freeze_extends_the_term_on_every_screen(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Заморожений", home)
    m = _membership(admin_client, a1, _plan(admin_client))
    assert admin_client.post(f"{API}/{m}/payments", json={"amount": "500"}).status_code == 201
    before = _get(admin_client, m)
    assert (before["status"], before["frozen"], before["freezes"]) == ("active", False, [])
    assert (before["effective_end_date"], before["frozen_days"]) == ("2026-03-20", 0)

    f = _freeze(admin_client, m, d(5), d(18), "  Травма   коліна ")
    assert f["membership_id"] == m and f["deleted"] is False
    assert (f["start_date"], f["end_date"], f["reason"]) == (
        "2026-03-05",
        "2026-03-18",
        "Травма коліна",
    )
    assert (f["days"], f["state"]) == (14, "current")
    got = _get(admin_client, m)
    assert (got["status"], got["frozen"], got["frozen_until"]) == ("frozen", True, "2026-03-18")
    assert (got["effective_end_date"], got["frozen_days"]) == ("2026-04-03", 14)
    assert got["freezes"] == [f]
    # Nothing else moved: the entered end date, the price, what is paid and owed.
    for key in ("end_date", "start_date", "price", "paid", "debt"):
        assert got[key] == before[key], key
    assert admin_client.get(f"{API}/{m}/freezes").json() == [f]
    listed = admin_client.get(API, params={"tab": "all"}).json()
    assert [(x["frozen"], x["effective_end_date"], x["freezes"]) for x in listed] == [
        (True, "2026-04-03", None)
    ]

    # The list: the date with the freeze and what was added.
    html = admin_client.get("/membership").text
    cell = re.search(r"<td[^>]*data-ends>(.*?)</td>", html, re.S)
    assert cell and _text(cell.group(1)) == "03.04.2026 +14 днів заморожування"
    phone = re.search(r"data-plan-phone>(.*?)\n", html)
    assert phone and "03.04.2026 · +14 днів заморожування" in _text(phone.group(1))
    assert "Заморожений" in html
    # The page: both dates, until when it is frozen, the history and the sum.
    page = _text(admin_client.get(f"/membership/{m}").text)
    assert "Діє до 03.04.2026 без заморожування — до 20.03.2026" in page
    assert "Заморожено до 18.03.2026 включно" in page
    assert "05.03.2026 – 18.03.2026 · 14 днів · Травма коліна Триває" in page
    assert (
        "Усього заморожено: 14 днів. Діє до 20.03.2026, "
        "з урахуванням заморожування — до 03.04.2026." in page
    )
    assert "Дата без заморожування. З урахуванням заморожування — до 03.04.2026." in page
    # The profile of the athlete.
    profile = _text(admin_client.get(f"/athletes/{a1}").text)
    assert "01.03.2026 – 03.04.2026 +14 днів заморожування" in profile
    assert "Заморожено до 18.03.2026 включно" in profile

    # The day after the freeze it is a membership like any other, with the longer term.
    _at(monkeypatch, d(19))
    got = _get(admin_client, m)
    assert (got["status"], got["frozen"], got["frozen_until"]) == ("active", False, None)
    assert got["freezes"][0]["state"] == "past" and got["effective_end_date"] == "2026-04-03"
    assert "Заморожено до" not in admin_client.get(f"/membership/{m}").text
    _at(monkeypatch, d(27))
    assert _term(admin_client, m)[0] == "expiring"  # seven days before 03.04
    _at(monkeypatch, d(3, 4))
    assert _term(admin_client, m)[0] == "expiring"  # its last day
    _at(monkeypatch, d(4, 4))
    assert _term(admin_client, m) == ("expired", "2026-04-03", 14)
    assert [x["id"] for x in admin_client.get(API, params={"tab": "expired"}).json()] == [m]


def test_lists_sort_and_choose_by_the_end_with_the_freeze(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    plan = _plan(admin_client)
    frozen = _membership(admin_client, athlete(admin_client, "Перший", home), plan)
    plain = _membership(
        admin_client, athlete(admin_client, "Другий", home), plan, end_date=d(25).isoformat()
    )
    assert [x["id"] for x in admin_client.get(API, params={"tab": "all"}).json()] == [
        frozen,
        plain,
    ]
    _freeze(admin_client, frozen, d(5), d(18))  # now it ends on 03.04, after 25.03
    assert [x["id"] for x in admin_client.get(API, params={"tab": "all"}).json()] == [
        plain,
        frozen,
    ]
    # Which membership of an athlete is the current one goes by that end too.
    two = athlete(admin_client, "Третій", home)
    short = _membership(admin_client, two, plan, end_date=d(12).isoformat())
    longer = _membership(admin_client, two, plan, end_date=d(15).isoformat(), confirm=True)
    assert longer in {x["id"] for x in admin_client.get(API, params={"tab": "all"}).json()}
    _freeze(admin_client, short, d(2), d(9))  # eight days: it ends on the 20th now
    assert short in {x["id"] for x in admin_client.get(API, params={"tab": "all"}).json()}
    assert "20.03.2026 +8 днів заморожування" in _text(admin_client.get(f"/athletes/{two}").text)


# ---- criterion 12: an open period, and ending it ----------------------------------------------


def test_an_open_period_moves_the_end_until_it_is_ended(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = club(admin_client, "Дім")
    m = _membership(admin_client, athlete(admin_client, "Відкритий", home), _plan(admin_client))
    _at(monkeypatch, d(5))
    f = _freeze(admin_client, m, d(5))
    assert (f["end_date"], f["days"], f["state"]) == (None, 0, "current")
    got = _get(admin_client, m)
    assert (got["status"], got["frozen"], got["frozen_until"]) == ("frozen", True, None)
    assert _term(admin_client, m) == ("frozen", "2026-03-20", 0)  # the first day is not over
    page = _text(admin_client.get(f"/membership/{m}").text)
    assert "Заморожено, дата завершення не визначена" in page
    assert "з 05.03.2026, без дати завершення · 0 днів" in page
    _at(monkeypatch, d(6))
    assert _term(admin_client, m) == ("frozen", "2026-03-21", 1)
    _at(monkeypatch, d(10))
    assert _term(admin_client, m) == ("frozen", "2026-03-25", 5)
    # Long after the entered end date it is still frozen, not expired.
    _at(monkeypatch, d(1, 6))
    assert _term(admin_client, m)[0] == "frozen"

    # Ended on the 10th: the 9th is the last frozen day, the end date stays where it was.
    _at(monkeypatch, d(10))
    r = admin_client.post(f"{API}/freezes/{f['id']}/end")
    assert r.status_code == 200, r.text
    assert (r.json()["end_date"], r.json()["days"], r.json()["state"]) == ("2026-03-09", 5, "past")
    assert _term(admin_client, m) == ("active", "2026-03-25", 5)
    _at(monkeypatch, d(30))
    assert _term(admin_client, m) == ("expired", "2026-03-25", 5)  # and it moves no more
    # Ending what is over changes nothing.
    r = admin_client.post(f"{API}/freezes/{f['id']}/end")
    assert r.status_code == 200 and r.json()["end_date"] == "2026-03-09"

    # A period with an end that still runs is ended the same way.
    _at(monkeypatch, d(12))
    late = _freeze(admin_client, m, d(11), d(20))
    assert _term(admin_client, m) == ("frozen", "2026-04-04", 15)
    r = admin_client.post(f"/membership/freezes/{late['id']}/end", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/membership/{m}"
    assert _periods(admin_client, m) == [("2026-03-05", "2026-03-09"), ("2026-03-11", "2026-03-11")]
    assert _term(admin_client, m) == ("active", "2026-03-26", 6)


def test_ending_a_freeze_on_the_day_it_started_takes_it_away(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch, db: Session
) -> None:
    home = club(admin_client, "Дім")
    m = _membership(admin_client, athlete(admin_client, "Помилка", home), _plan(admin_client))
    f = _freeze(admin_client, m, TODAY)
    assert _term(admin_client, m)[0] == "frozen"
    page = admin_client.get(f"/membership/{m}").text
    assert "Скасувати заморожування? Воно почалося сьогодні" in page  # what the button asks
    r = admin_client.post(f"{API}/freezes/{f['id']}/end")
    assert r.status_code == 200 and r.json()["deleted"] is True
    assert _get(admin_client, m)["freezes"] == [] and _term(admin_client, m) == (
        "active",
        "2026-03-20",
        0,
    )
    # No period with its last day before its first one was stored: it is in the trash.
    row = db.get(MembershipFreeze, f["id"])
    assert row is not None and row.end_date is None and row.deleted_at is not None
    assert [i["id"] for i in _trash(admin_client)] == [f["id"]]
    # A freeze that is still to come is not running: there is nothing to end, and
    # "end" does not take it away (see test_ending_a_period_that_has_not_started).
    planned = _freeze(admin_client, m, d(15), d(18))
    assert planned["state"] == "planned" and _term(admin_client, m) == ("active", "2026-03-24", 4)
    assert "data-freeze-end" not in admin_client.get(f"/membership/{m}").text  # no button for it
    assert admin_client.post(f"{API}/freezes/{planned['id']}/end").status_code == 422
    assert admin_client.delete(f"{API}/freezes/{planned['id']}").status_code == 204
    assert _term(admin_client, m) == ("active", "2026-03-20", 0)
    # The day after it started there is a frozen day to keep.
    kept = _freeze(admin_client, m, TODAY)
    _at(monkeypatch, d(11))
    assert "Останній заморожений день — учора" in admin_client.get(f"/membership/{m}").text
    r = admin_client.post(f"{API}/freezes/{kept['id']}/end")
    assert (r.json()["deleted"], r.json()["end_date"], r.json()["days"]) == (False, "2026-03-10", 1)


# ---- criterion 13: what is refused -------------------------------------------------------------


def test_periods_that_do_not_fit_are_refused(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    m = _membership(admin_client, athlete(admin_client, "Правила", home), _plan(admin_client))
    first = _freeze(admin_client, m, d(5), d(8))  # four days: the term ends on the 24th
    cases: list[tuple[date | None, date | None, dict[str, str]]] = [
        (None, None, {"start_date": "membership.error.freeze_start"}),
        (d(12), d(11), {"end_date": "membership.error.freeze_order"}),
        (d(8), d(9), {"start_date": "membership.error.freeze_overlap"}),  # shares the 8th
        (d(4), d(5), {"start_date": "membership.error.freeze_overlap"}),  # shares the 5th
        (d(3), None, {"start_date": "membership.error.freeze_overlap"}),  # open: every later day
        (d(28, 2), d(2), {"start_date": "membership.error.freeze_outside"}),
        (d(25), d(26), {"start_date": "membership.error.freeze_outside"}),  # after the 24th
    ]
    for start, end, errors in cases:
        refused = _freeze(admin_client, m, start, end, expect=422)
        assert refused["errors"] == errors, (start, end)
    assert _periods(admin_client, m) == [("2026-03-05", "2026-03-08")]

    # Only the start must be inside the term, as the earlier periods made it: the 24th
    # is its last day now, and the end may pass the entered end date.
    tail = _freeze(admin_client, m, d(24), d(30))
    assert _term(admin_client, m) == ("active", "2026-03-31", 11)
    # After an open period nothing can follow.
    r = admin_client.patch(f"{API}/freezes/{first['id']}", json={"end_date": None})
    assert r.status_code == 422 and r.json()["errors"] == {
        "start_date": "membership.error.freeze_overlap"
    }
    # A correction that takes an earlier period's days would leave a later one outside
    # the term: refused at the period being corrected, with the later one named.
    r = admin_client.patch(f"{API}/freezes/{first['id']}", json={"end_date": d(5).isoformat()})
    assert r.status_code == 422 and r.json()["errors"] == {
        "_": "membership.error.freeze_leaves_outside"
    }
    assert r.json()["period"] == {"start_date": "2026-03-24", "end_date": "2026-03-30"}
    assert _periods(admin_client, m) == [("2026-03-05", "2026-03-08"), ("2026-03-24", "2026-03-30")]

    # The dates of the membership itself: every period must still start inside them.
    for body, field in (
        ({"end_date": d(4).isoformat()}, "end_date"),
        ({"start_date": d(6).isoformat()}, "start_date"),
        ({"end_date": d(19).isoformat()}, "end_date"),  # the tail would start after the term
    ):
        r = admin_client.patch(f"{API}/{m}", json=body)
        assert r.status_code == 422 and r.json()["errors"] == {
            field: "membership.error.freeze_dates"
        }, body
    assert admin_client.delete(f"{API}/freezes/{tail['id']}").status_code == 204
    r = admin_client.patch(f"{API}/{m}", json={"end_date": d(10).isoformat()})
    assert r.status_code == 200 and r.json()["effective_end_date"] == "2026-03-14"
    # A note can be changed whatever the periods are.
    assert admin_client.patch(f"{API}/{m}", json={"note": "Ок"}).status_code == 200


def test_a_refused_form_says_why_under_the_field_and_saves_nothing(
    admin_client: TestClient,
) -> None:
    home = club(admin_client, "Дім")
    m = _membership(admin_client, athlete(admin_client, "Форма", home), _plan(admin_client))
    first = _freeze(admin_client, m, d(5), d(8))
    second = _freeze(admin_client, m, d(12), d(14))

    def add(**form: str) -> Any:
        return admin_client.post(f"/membership/{m}/freezes", data=form, follow_redirects=False)

    r = add(start_date="2026-03-16", end_date="2026-03-15", reason="Хвороба")
    assert r.status_code == 422
    assert "Дата «до» не може бути раніше дати «від»." in r.text
    # The form that failed is open, with what was typed and the field marked.
    assert re.search(r"<details[^>]*\bopen\b[^>]*data-freeze-add>", r.text)
    assert 'value="2026-03-16"' in r.text and 'value="Хвороба"' in r.text
    field = re.search(r'<input[^>]*id="fz-new-end"[^>]*>', r.text)
    assert field and 'aria-invalid="true"' in field.group(0) and "fz-new-end-err" in field.group(0)
    assert '<details class="group" open>' not in r.text  # the other forms stay closed

    for form, text in (
        ({"start_date": ""}, "Вкажіть дату початку заморожування."),
        # Which period is in the way is named.
        (
            {"start_date": "2026-03-13"},
            "Цей період перетинається із заморожуванням 12.03.2026 – 14.03.2026.",
        ),
        (
            {"start_date": "2026-03-10", "end_date": "2026-03-12"},
            "Цей період перетинається із заморожуванням 12.03.2026 – 14.03.2026.",
        ),
        ({"start_date": "2026-04-20"}, "Заморожування має починатися в межах дії абонемента."),
        ({"start_date": "2026-03-16", "reason": "х" * 301}, "Задовге значення."),
    ):
        r = add(**form)
        assert r.status_code == 422 and text in r.text, form
        assert re.search(r"<details[^>]*\bopen\b[^>]*data-freeze-add>", r.text), form

    # Correcting a period: its own form is open, the others are not.
    r = admin_client.post(
        f"/membership/freezes/{second['id']}",
        data={"start_date": "2026-03-07", "end_date": "2026-03-14", "reason": ""},
        follow_redirects=False,
    )
    assert r.status_code == 422
    assert "Цей період перетинається із заморожуванням 05.03.2026 – 08.03.2026." in r.text
    assert r.text.count('<details class="group" open>') == 1
    assert f'id="fz-{second["id"]}-start"' in r.text and 'value="2026-03-07"' in r.text
    assert not re.search(r"<details[^>]*\bopen\b[^>]*data-freeze-add>", r.text)
    assert _periods(admin_client, m) == [
        (first["start_date"], first["end_date"]),
        (second["start_date"], second["end_date"]),
    ]
    # A good form is saved and says so.
    r = add(start_date="2026-03-16", end_date="2026-03-17", reason="Збори")
    assert r.status_code == 303
    assert "Заморожування збережено." in admin_client.get(r.headers["location"]).text
    assert len(_periods(admin_client, m)) == 3


# ---- criterion 14: corrections recount, an unchanged save does not ----------------------------


def test_correcting_and_removing_a_period_recounts_the_end(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    m = _membership(admin_client, athlete(admin_client, "Виправлення", home), _plan(admin_client))
    f = _freeze(admin_client, m, d(5), d(18), "Травма")
    url = f"{API}/freezes/{f['id']}"
    assert _term(admin_client, m) == ("frozen", "2026-04-03", 14)
    # Saved as it is, by the API and by the form, many times: the end does not move.
    same = {"start_date": "2026-03-05", "end_date": "2026-03-18", "reason": "Травма"}
    for _ in range(3):
        assert admin_client.patch(url, json=same).status_code == 200
        assert admin_client.patch(url, json={}).status_code == 200
        r = admin_client.post(f"/membership/freezes/{f['id']}", data=same, follow_redirects=False)
        assert r.status_code == 303
    assert _term(admin_client, m) == ("frozen", "2026-04-03", 14)
    assert len(_periods(admin_client, m)) == 1

    r = admin_client.patch(url, json={"end_date": "2026-03-09"})
    assert r.status_code == 200 and (r.json()["days"], r.json()["state"]) == (5, "past")
    assert _term(admin_client, m) == ("active", "2026-03-25", 5)
    r = admin_client.patch(url, json={"end_date": None})  # opened again
    assert r.json()["state"] == "current" and _term(admin_client, m) == ("frozen", "2026-03-25", 5)
    r = admin_client.patch(url, json={"start_date": "2026-03-08", "end_date": "2026-03-08"})
    assert (r.json()["days"], r.json()["reason"]) == (1, "Травма")  # what was not sent stays
    r = admin_client.patch(url, json={"reason": ""})
    assert r.json()["reason"] is None and _term(admin_client, m) == ("active", "2026-03-21", 1)
    assert admin_client.delete(url).status_code == 204
    assert _term(admin_client, m) == ("active", "2026-03-20", 0)
    assert _get(admin_client, m)["freezes"] == []
    assert "Абонемент не заморожували." in admin_client.get(f"/membership/{m}").text


# ---- a later period that fits the term only because of an earlier one --------------------------

LEAVES = {"_": "membership.error.freeze_leaves_outside"}


def test_a_period_another_one_depends_on_is_not_ended_removed_or_shortened(
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    m = _membership(admin_client, athlete(admin_client, "Залежний", home), _plan(admin_client))
    first = _freeze(admin_client, m, d(15), d(10, 4))  # 27 days: the term ends on 16.04
    later = _freeze(admin_client, m, d(12, 4), d(14, 4))  # fits only because of the first
    assert _term(admin_client, m) == ("active", "2026-04-19", 30)
    _at(monkeypatch, d(18))
    named = {"start_date": "2026-04-12", "end_date": "2026-04-14"}
    text = (
        "Тоді заморожування 12.04.2026 – 14.04.2026 почнеться вже після закінчення "
        "абонемента. Спершу виправте або видаліть цей період."
    )
    one, two = f"/membership/freezes/{first['id']}", f"{API}/freezes/{first['id']}"

    def kept() -> None:
        assert _periods(admin_client, m) == [
            ("2026-03-15", "2026-04-10"),
            ("2026-04-12", "2026-04-14"),
        ]
        assert _term(admin_client, m) == ("frozen", "2026-04-19", 30)

    # The API: ending, removing, making shorter. Each names the later period.
    for r in (
        admin_client.post(f"{two}/end"),
        admin_client.delete(two),
        admin_client.patch(two, json={"end_date": "2026-03-20"}),
    ):
        assert r.status_code == 422, r.text
        assert (r.json()["errors"], r.json()["period"]) == (LEAVES, named)
    kept()
    assert _trash(admin_client) == []

    # The page says it where the user acted. Ending: under the button of that period.
    r = admin_client.post(f"{one}/end", follow_redirects=False)
    assert r.status_code == 422
    under = re.search(r"<p[^>]*data-freeze-end-refused[^>]*>(.*?)</p>", r.text, re.S)
    assert under and _text(under.group(1)) == text
    row = r.text[r.text.index(f'data-freeze="{first["id"]}"') :]
    assert "data-freeze-end-refused" in row[: row.index("</li>")]
    assert '<details class="group" open>' not in r.text
    # Removing and correcting: in the form of that period, which is the one open.
    form = {"start_date": "2026-03-15", "end_date": "2026-03-20", "reason": ""}
    for r in (
        admin_client.post(f"{one}/delete", follow_redirects=False),
        admin_client.post(one, data=form, follow_redirects=False),
    ):
        assert r.status_code == 422
        assert r.text.count('<details class="group" open>') == 1
        opened = r.text[r.text.index('<details class="group" open>') :]
        opened = opened[: opened.index("</details>")]
        assert f'action="{one}"' in opened
        said = re.search(r"<p[^>]*data-freeze-error[^>]*>(.*?)</p>", opened, re.S)
        assert said and _text(said.group(1)) == text
        assert r.text.count("почнеться вже після закінчення") == 1  # nowhere else
    kept()

    # A coach who may only propose is told at once, not after the administrator looked.
    set_level(admin_client, seed, "membership", "propose")
    r = coach_client.post(f"{two}/end")
    assert r.status_code == 422 and r.json()["errors"] == LEAVES
    assert db.scalars(select(ChangeRequest)).all() == []
    # What does not touch the term goes through: the reason, a longer freeze.
    r = admin_client.patch(two, json={"reason": "Табір", "end_date": "2026-04-11"})
    assert r.status_code == 200, r.text
    assert admin_client.patch(two, json={"end_date": "2026-04-10"}).status_code == 200
    kept()

    # The later period removed first: the earlier one ends, and the term is the right one.
    assert admin_client.delete(f"{API}/freezes/{later['id']}").status_code == 204
    r = admin_client.post(f"{two}/end")
    assert r.status_code == 200 and r.json()["end_date"] == "2026-03-17"
    assert _term(admin_client, m) == ("expiring", "2026-03-23", 3)
    # The later one does not come back from the trash to stand outside the term.
    r = admin_client.post(f"/api/v1/admin/trash/membership_freeze/{later['id']}/restore")
    assert r.status_code == 422
    assert r.json()["detail"]["errors"] == {"_": "membership.error.freeze_outside"}


def test_the_end_of_a_freeze_is_not_approved_once_another_period_depends_on_it(
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    m = _membership(admin_client, athlete(admin_client, "Погодження", home), _plan(admin_client))
    first = _freeze(admin_client, m, d(15), d(10, 4))
    set_level(admin_client, seed, "membership", "propose")
    _at(monkeypatch, d(18))
    r = coach_client.post(f"{API}/freezes/{first['id']}/end")
    assert r.status_code == 202, r.text
    later = _freeze(admin_client, m, d(12, 4), d(14, 4))  # entered while the request waited
    approve = f"/api/v1/changes/{r.json()['change_id']}/approve"
    refused = admin_client.post(approve, json={"note": ""})
    assert refused.status_code == 422 and LEAVES["_"] in refused.text
    assert _periods(admin_client, m)[0] == ("2026-03-15", "2026-04-10")
    assert admin_client.delete(f"{API}/freezes/{later['id']}").status_code == 204
    assert admin_client.post(approve, json={"note": ""}).status_code == 200
    assert _periods(admin_client, m) == [("2026-03-15", "2026-03-17")]
    assert _term(admin_client, m) == ("expiring", "2026-03-23", 3)


# ---- "end" is for a freeze that runs -----------------------------------------------------------


def test_ending_a_period_that_has_not_started_is_refused(
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Taking a period away is a delete: the administrator's, and not with freezing off."""
    home = club(admin_client, "Дім", [seed.coach.id])
    m = _membership(admin_client, athlete(admin_client, "Запланований", home), _plan(admin_client))
    planned = _freeze(admin_client, m, d(15), d(18))
    assert planned["state"] == "planned"
    set_level(admin_client, seed, "membership", "write")
    not_started = {"_": "membership.error.freeze_not_started"}
    web_url = f"/membership/freezes/{planned['id']}/end"

    def refused() -> None:
        for client in (coach_client, admin_client):
            r = client.post(f"{API}/freezes/{planned['id']}/end")
            assert r.status_code == 422 and r.json()["errors"] == not_started, r.text
            r = client.post(web_url, follow_redirects=False)
            assert r.status_code == 422
            said = re.search(r"<p[^>]*data-freeze-end-refused[^>]*>(.*?)</p>", r.text, re.S)
            assert said and _text(said.group(1)).startswith("Це заморожування ще не почалося.")
            # The page does not offer it either.
            assert "data-freeze-end>" not in client.get(f"/membership/{m}").text
        assert _periods(admin_client, m) == [("2026-03-15", "2026-03-18")]
        assert _trash(admin_client) == []

    _switch(admin_client, False)  # where the coach got a delete past the switch
    refused()
    _switch(admin_client, True)
    refused()
    # No change request for it either.
    set_level(admin_client, seed, "membership", "propose")
    assert coach_client.post(f"{API}/freezes/{planned['id']}/end").status_code == 422
    assert db.scalars(select(ChangeRequest)).all() == []
    set_level(admin_client, seed, "membership", "write")
    # It is corrected by whoever may change memberships and removed by the administrator.
    r = coach_client.patch(f"{API}/freezes/{planned['id']}", json={"end_date": "2026-03-17"})
    assert r.status_code == 200, r.text
    assert coach_client.delete(f"{API}/freezes/{planned['id']}").status_code == 403
    # On its first day it runs: "end" takes it away, with the switch off too (the
    # membership would stay frozen otherwise).
    _switch(admin_client, False)
    _at(monkeypatch, d(15))
    r = coach_client.post(f"{API}/freezes/{planned['id']}/end")
    assert r.status_code == 200 and r.json()["deleted"] is True
    assert _periods(admin_client, m) == [] and len(_trash(admin_client)) == 1


def test_with_freezing_off_a_period_another_one_depends_on_says_what_to_do(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    """The running period cannot be ended because of the later one, and the later one
    cannot be corrected or removed while freezing is off: the refusal says who can
    switch it on and where, not "correct that period first"."""
    home = club(admin_client, "Дім", [seed.coach.id])
    m = _membership(admin_client, athlete(admin_client, "Глухий кут", home), _plan(admin_client))
    running = _freeze(admin_client, m, d(8), d(30))  # 23 days: the term ends on 12.04
    later = _freeze(admin_client, m, d(5, 4), d(6, 4))
    set_level(admin_client, seed, "membership", "write")
    api_end = f"{API}/freezes/{running['id']}/end"
    web_end = f"/membership/freezes/{running['id']}/end"
    named = {"start_date": "2026-04-05", "end_date": "2026-04-06"}

    def said(client: TestClient) -> str:
        r = client.post(web_end, follow_redirects=False)
        assert r.status_code == 422
        under = re.search(r"<p[^>]*data-freeze-end-refused[^>]*>(.*?)</p>", r.text, re.S)
        assert under
        return _text(under.group(1))

    # Freezing is on: correct or remove the later period first.
    r = admin_client.post(api_end)
    assert r.status_code == 422 and (r.json()["errors"], r.json()["period"]) == (LEAVES, named)
    assert said(coach_client).endswith("Спершу виправте або видаліть цей період.")

    _switch(admin_client, False)
    for client in (admin_client, coach_client):
        assert "data-freeze-end>" in client.get(f"/membership/{m}").text  # the button is there
        r = client.post(api_end)
        assert r.status_code == 422, r.text
        assert r.json()["errors"] == {"_": "membership.error.freeze_leaves_outside_off"}
        assert r.json()["period"] == named
        text = said(client)
        assert "05.04.2026 – 06.04.2026" in text and "у клубі вимкнено" in text
        assert "«Загальні налаштування»" in text and "Спершу виправте" not in text
        # The switch itself is as tight as it was: the later period stays out of reach.
        r = client.patch(f"{API}/freezes/{later['id']}", json={"end_date": "2026-04-05"})
        assert r.status_code == 422 and r.json()["errors"] == OFF
    assert admin_client.delete(f"{API}/freezes/{later['id']}").status_code == 422
    assert len(_periods(admin_client, m)) == 2

    # The administrator switches it on, removes the later period; then, off again, the
    # running one is ended as before.
    _switch(admin_client, True)
    assert admin_client.delete(f"{API}/freezes/{later['id']}").status_code == 204
    _switch(admin_client, False)
    r = coach_client.post(api_end)
    assert r.status_code == 200 and r.json()["end_date"] == "2026-03-09"


# ---- the freeze card: its buttons ---------------------------------------------------------------


def test_the_card_offers_one_more_period_quietly_and_saves_before_it_deletes(
    admin_client: TestClient,
) -> None:
    home = club(admin_client, "Дім")
    m = _membership(admin_client, athlete(admin_client, "Кнопки", home), _plan(admin_client))

    def add_button() -> tuple[str, str]:
        page = admin_client.get(f"/membership/{m}").text
        found = re.search(
            r'<details[^>]*data-freeze-add>\s*<summary class="([^"]*)"[^>]*>(.*?)</summary>',
            page,
            re.S,
        )
        assert found
        return _text(found.group(2)), found.group(1)

    # No period yet: freezing is the action of the card.
    label, classes = add_button()
    assert label == "Заморозити" and "btn-secondary" in classes
    # A freeze runs: its end is the action; one more period is still possible (an
    # earlier one that was forgotten), under a name that says so and as a quiet button.
    f = _freeze(admin_client, m, d(8))
    label, classes = add_button()
    assert label == "Додати період"
    assert "btn-ghost" in classes and "btn-secondary" not in classes
    assert "btn-primary" not in classes
    page = admin_client.get(f"/membership/{m}").text
    card = page[page.index("data-freeze-card") : page.index("data-freeze-total")]
    assert "Завершити заморожування" in card and "Заморозити" not in _text(card)
    # In the form of a period the keyboard reaches "save" before "delete".
    form = card[card.index(f'action="/membership/freezes/{f["id"]}"') :]
    form = form[: form.index("</form>")]
    assert 0 < form.index("Зберегти") < form.index("Видалити")
    # The quiet button adds a period like the first one did.
    r = admin_client.post(
        f"/membership/{m}/freezes",
        data={"start_date": "2026-03-03", "end_date": "2026-03-04", "reason": "Забули"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and len(_periods(admin_client, m)) == 2


# ---- frozen days and the count of trainings ---------------------------------------------------


def test_frozen_days_are_not_charged_and_the_longer_term_is(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Рахований", home)
    m = _membership(admin_client, a1, _plan(admin_client, 8, "8 тренувань"))
    for day in (d(2), d(3)):
        _train(admin_client, home, {a1: "present"}, day)
    assert _numbers(admin_client, m) == (8, 2, 6, 0)
    f = _freeze(admin_client, m, d(5), d(7))  # three days: the term ends on the 23rd
    # A present mark on a frozen day is never refused; it is charged to nobody.
    on_fifth = _train(admin_client, home, {a1: "present"}, d(5))
    _train(admin_client, home, {a1: "present"}, d(6))
    assert _numbers(admin_client, m) == (8, 2, 6, 0)
    _train(admin_client, home, {a1: "present"}, d(8))
    assert _numbers(admin_client, m) == (8, 3, 5, 0)
    assert _used_days(admin_client, m) == ["02.03", "03.03", "08.03"]
    # The sheet of a frozen day says so; the sheet of another day does not.
    assert _chips(admin_client, home, d(6)) == {"Абонемент заморожено": "sky"}
    assert _chips(admin_client, home, d(8)) == {}

    # The days after the entered end date belong to the membership: 21.03 - 23.03.
    _at(monkeypatch, d(24))
    for day in (d(22), d(23), d(24)):
        _train(admin_client, home, {a1: "present"}, day)
    assert _numbers(admin_client, m) == (8, 5, 3, 0)
    assert _used_days(admin_client, m) == ["02.03", "03.03", "08.03", "22.03", "23.03"]

    # The period removed: its days are charged, the days after the 20th are not.
    assert admin_client.delete(f"{API}/freezes/{f['id']}").status_code == 204
    assert _used_days(admin_client, m) == ["02.03", "03.03", "05.03", "06.03", "08.03"]
    # Restored from the trash: as it was.
    r = admin_client.post(f"/api/v1/admin/trash/membership_freeze/{f['id']}/restore")
    assert r.status_code == 204, r.text
    assert _used_days(admin_client, m) == ["02.03", "03.03", "08.03", "22.03", "23.03"]
    # A training of a frozen day deleted and restored is still charged to nobody; one
    # of an ordinary day comes back into the count.
    for sid, used in ((on_fifth, 5), (_train(admin_client, home, {}, d(8)), 4)):
        assert admin_client.delete(f"/api/v1/attendance/sessions/{sid}").status_code == 204
        assert _numbers(admin_client, m)[1] == used
        r = admin_client.post(f"/api/v1/admin/trash/attendance_session/{sid}/restore")
        assert r.status_code == 204, r.text
        assert _numbers(admin_client, m) == (8, 5, 3, 0)


def test_a_visit_on_a_frozen_day_is_not_over_the_limit_either(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Понад", home)
    m = _membership(admin_client, a1, _plan(admin_client, 2, "2 тренування"))
    for day in (d(2), d(3), d(6)):
        _train(admin_client, home, {a1: "present"}, day)
    assert _numbers(admin_client, m) == (2, 2, 0, 1)
    assert _chips(admin_client, home, d(6)) == {"Понад абонемент": "red"}
    f = _freeze(admin_client, m, d(5), d(7))
    assert _numbers(admin_client, m) == (2, 2, 0, 0)  # the 6th is frozen: not over the limit
    assert _chips(admin_client, home, d(6)) == {"Абонемент заморожено": "sky"}
    assert _term(admin_client, m)[0] == "used_up"
    # Frozen today and used up: "used up" wins.
    _freeze(admin_client, m, d(9))
    assert _term(admin_client, m)[0] == "used_up"
    assert admin_client.delete(f"{API}/freezes/{f['id']}").status_code == 204
    assert _numbers(admin_client, m) == (2, 2, 0, 1)

    # Another membership valid on the frozen day takes the training.
    a2 = athlete(admin_client, "Двоє", home)
    frozen = _membership(admin_client, a2, _plan(admin_client, 8, "8 тренувань"))
    other = _membership(
        admin_client,
        a2,
        _plan(admin_client, 6, "6 тренувань"),
        end_date=d(31).isoformat(),
        confirm=True,
    )
    _freeze(admin_client, frozen, d(5), d(18))  # it ends on 03.04 now, after the other one
    _train(admin_client, home, {a2: "present"}, d(4), hour="09:00")
    _train(admin_client, home, {a2: "present"}, d(6), hour="09:00")
    assert _numbers(admin_client, frozen) == (8, 0, 8, 0)
    assert _numbers(admin_client, other) == (6, 2, 4, 0)  # it ends earlier: used first
    # The sheet of the 6th: the first athlete's mark is over the limit again; nothing
    # about the second one, whose other membership took the training.
    assert _chips(admin_client, home, d(6)) == {"Понад абонемент": "red"}


# ---- states, tabs, the widget, the report ------------------------------------------------------


def test_states_tabs_widget_and_report_go_by_the_end_with_the_freeze(
    admin_client: TestClient,
) -> None:
    home = club(admin_client, "Дім")
    plan = _plan(admin_client)
    enable_widgets(admin_client, "membership_overview")

    def issue(last: str, start: date, end: date) -> str:
        who = athlete(admin_client, last, home)
        dates = {"start_date": start.isoformat(), "end_date": end.isoformat()}
        return _membership(admin_client, who, plan, **dates)

    frozen = issue("Заморожений", d(1), d(11))
    _freeze(admin_client, frozen, d(8))  # open: 13.03 today, a day later each day
    ending = issue("Закінчується", d(1), d(12))
    long = issue("Довгий", d(1), d(20, 4))
    over = issue("Минулий", d(1, 2), d(28, 2))
    _freeze(admin_client, over, d(10, 2), d(14, 2))  # five days: over on 05.03
    saved = issue("Подовжений", d(1, 2), d(5))
    _freeze(admin_client, saved, d(20, 2), d(28, 2))  # nine days: valid through 14.03

    def tab(name: str) -> set[str]:
        return {x["id"] for x in admin_client.get(API, params={"tab": name}).json()}

    assert {m: _term(admin_client, m)[0] for m in (frozen, ending, long, over, saved)} == {
        frozen: "frozen",  # not "expiring", though it ends in three days
        ending: "expiring",
        long: "active",
        over: "expired",
        saved: "expiring",  # the entered end date has passed, the frozen days keep it valid
    }
    assert tab("active") == {frozen, ending, long, saved}
    assert tab("expiring") == {ending, saved}
    assert tab("expired") == {over}

    html = admin_client.get("/").text

    def widget(name: str) -> str:
        row = re.search(rf'href="/membership\?tab={name}".*?</a>', html, re.S)
        assert row, name
        return re.findall(r"tabular-nums\">(\d+)<", row.group(0))[0]

    assert (widget("expired"), widget("expiring")) == ("1", "2")

    body: dict[str, Any] = {
        "dataset": "athletes",
        "filters": {},
        "columns": ["last_name", "membership_status", "membership_until"],
    }
    rows = {
        r["cells"][0]: r["cells"][1:]
        for r in admin_client.post("/api/v1/reports/run", json=body).json()["rows"]
    }
    assert rows["Подовжений"][0] == "Закінчується" and "14.03.2026" in rows["Подовжений"][1]
    assert rows["Минулий"][0] == "Прострочений" and "05.03.2026" in rows["Минулий"][1]
    assert rows["Заморожений"][0] == "Заморожений" and "13.03.2026" in rows["Заморожений"][1]
    for state, names in (
        ("frozen", ["Заморожений"]),
        ("expired", ["Минулий"]),
        ("expiring", ["Закінчується", "Подовжений"]),
    ):
        body["filters"] = {"membership_state": state}
        got = admin_client.post("/api/v1/reports/run", json=body).json()["rows"]
        assert sorted(r["cells"][0] for r in got) == names, state


# ---- reminders ---------------------------------------------------------------------------------


def test_reminders_go_by_the_end_with_the_freeze(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім")
    plan = _plan(admin_client)

    def issue(last: str, end: date) -> str:
        who = athlete(admin_client, last, home)
        return _membership(admin_client, who, plan, end_date=end.isoformat())

    issue("Звичайний", d(20))
    longer = issue("Подовжений", d(20))
    _freeze(admin_client, longer, d(5), d(7))  # ends on the 23rd
    opened = issue("Відкритий", d(11))
    _freeze(admin_client, opened, d(8))  # every day its end is three days ahead
    running = issue("Триває", d(12))
    _freeze(admin_client, running, d(11), d(18))  # eight days: ends on the 20th, frozen till 18th
    _rule(db, seed, user_ids=[seed.admin.id], to_cabinets=False)  # three days before

    def told(day: date) -> list[str]:
        """What the scan of ``day`` tells that was not told before."""
        before = {x.id for x in _mine(db, seed.admin)}
        _scan(db, day)
        new = [x for x in _mine(db, seed.admin) if x.id not in before]
        return sorted(f"{x.title} | {x.body}" for x in new)

    # Nobody ends in three days, though "Відкритий" always does by the arithmetic: while
    # a freeze without a last day runs, nobody knows the end.
    for day in (d(10), d(11), d(14), d(16)):
        assert told(day) == [], day
    # Three days before the 20th: the one without a freeze, and "Триває", which ends on
    # the 20th too. Its end is certain, so it is told though that day is frozen, with
    # the day the freeze ends. "Подовжений" ends on the 23rd.
    plain, running_one = told(d(17))
    assert "Звичайний" in plain and "20.03.2026" in plain and "Заморожено" not in plain
    assert "Триває" in running_one and "20.03.2026" in running_one
    assert "через 3 дні" in running_one and "Заморожено до 18.03.2026 включно" in running_one
    for day in (d(18), d(19)):
        assert told(day) == [], day  # nothing is repeated once the freeze is over
    (only,) = told(d(20))
    assert "Подовжений" in only and "23.03.2026" in only and "через 3 дні" in only
    assert "Заморожено" not in only

    # The daily event names the same day.
    events: list[MembershipExpiring] = []
    bus.subscribe(MembershipExpiring, events.append)
    db.expire_all()
    assert daily_check(db, d(10)) == 0
    assert daily_check(db, d(13)) == 2  # seven days before the 20th: "Триває" as well
    assert {e.end_date for e in events} == {d(20)}
    assert running in {e.membership_id for e in events}
    assert daily_check(db, d(16)) == 1 and events[-1].end_date == d(23)
    assert events[-1].membership_id == longer


def _family(
    app: FastAPI, admin: TestClient, db: Session, last: str, member_club: str, login: str
) -> tuple[str, Any]:
    """A child and the parent's account (a cabinet): the athlete's id and the user."""
    child = portal_athlete(admin, last, _born(10), member_club)
    _join(app, _invite(admin, child, "parent")["url"], login)
    return child, _user(db, login)


def _new(db: Session, user: Any, seen: set[str]) -> list[str]:
    """The notices to ``user`` that are not in ``seen`` yet, as text; ``seen`` grows."""
    found = [x for x in _mine(db, user) if x.id not in seen]
    seen.update(x.id for x in found)
    return [f"{x.title} | {x.body}" for x in found]


def test_a_freeze_with_a_last_day_does_not_silence_the_reminder(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The end is certain, so it is told on its day though that day is frozen: a club
    closed for the holidays, and the parents must hear when the membership ends."""
    home = club(admin_client, "Дім")
    child, parent = _family(app, admin_client, db, "Канікули", home, "holidays")
    m = _membership(admin_client, child, _plan(admin_client), end_date=d(12).isoformat())
    _freeze(admin_client, m, d(11), d(18))  # eight days: it ends on the 20th
    _rule(db, seed, user_ids=[seed.admin.id])  # three days before, to the cabinets too
    staff: set[str] = set()
    family: set[str] = set()
    for day in (d(13), d(15), d(16)):
        assert _scan(db, day) == 0, day
    assert _scan(db, d(17)) == 2  # the administrator and the parent, on a frozen day
    (told,) = _new(db, seed.admin, staff)
    assert "Канікули" in told and "20.03.2026 (через 3 дні)" in told
    assert told.endswith("Заморожено до 18.03.2026 включно")
    (told,) = _new(db, parent, family)
    assert "20.03.2026" in told and "через 3 дні" in told
    assert told.endswith("Заморожено до 18.03.2026 включно")
    # Once: not on the last frozen day, not when the freeze is over, not on the last day.
    for day in (d(17), d(18), d(19), d(20), d(21)):
        assert _scan(db, day) == 0, day


def test_a_freeze_without_a_last_day_is_silent_and_its_end_is_told_when_it_is_known(
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = club(admin_client, "Дім")
    child, parent = _family(app, admin_client, db, "Відкритий", home, "opened")
    m = _membership(admin_client, child, _plan(admin_client))  # ends on the 20th
    _rule(db, seed, user_ids=[seed.admin.id])
    staff: set[str] = set()
    family: set[str] = set()
    assert _scan(db, d(17)) == 2  # as things are that day: the 20th
    assert "20.03.2026" in _new(db, seed.admin, staff)[0]
    assert "20.03.2026" in _new(db, parent, family)[0]
    _at(monkeypatch, d(18))
    f = _freeze(admin_client, m, d(18))  # nobody knows the end from now on
    # Three days are left on every one of these days by the arithmetic: no daily repeat.
    for day in (d(18), d(19), d(20), d(21), d(30), d(8, 4), d(9, 4)):
        assert _scan(db, day) == 0, day
    # Ended on 10.04: the last day is 12.04, and the day to tell it on (09.04) went by.
    _at(monkeypatch, d(10, 4))
    assert admin_client.post(f"{API}/freezes/{f['id']}/end").status_code == 200
    assert _term(admin_client, m) == ("expiring", "2026-04-12", 23)
    assert _scan(db, d(10, 4)) == 2
    (told,) = _new(db, seed.admin, staff)
    assert "Відкритий" in told and "12.04.2026 (через 2 дні)" in told
    assert "Заморожено" not in told
    (told,) = _new(db, parent, family)
    assert "12.04.2026" in told and "через 2 дні" in told
    for day in (d(10, 4), d(11, 4), d(12, 4), d(13, 4)):
        assert _scan(db, day) == 0, day  # once


def test_the_daily_event_goes_out_once_per_last_day_around_a_freeze(
    admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = club(admin_client, "Дім")
    plan = _plan(admin_client)
    closed = _membership(
        admin_client, athlete(admin_client, "Закритий", home), plan, end_date=d(12).isoformat()
    )
    _freeze(admin_client, closed, d(11), d(18))  # ends on the 20th
    opened = _membership(admin_client, athlete(admin_client, "Відкритий", home), plan)
    events: list[MembershipExpiring] = []
    bus.subscribe(MembershipExpiring, events.append)

    def published(day: date) -> list[tuple[str, date]]:
        db.expire_all()
        before = len(events)
        assert daily_check(db, day) == len(events) - before
        return sorted((e.membership_id, e.end_date) for e in events[before:])

    # Seven days before the 20th, a frozen day for one of them: both, once.
    assert published(d(13)) == sorted([(closed, d(20)), (opened, d(20))])
    assert published(d(13)) == []  # the job run again
    for day in (d(14), d(18), d(19), d(20)):
        assert published(day) == [], day
    # A freeze without a last day: silent while it runs, whatever the arithmetic says.
    _at(monkeypatch, d(18))
    f = _freeze(admin_client, opened, d(18))
    for day in (d(18), d(25), d(9, 4)):
        assert published(day) == [], day
    # Ended with two days left: published then, for the new last day, once.
    _at(monkeypatch, d(10, 4))
    assert admin_client.post(f"{API}/freezes/{f['id']}/end").status_code == 200
    assert published(d(10, 4)) == [(opened, d(12, 4))]
    for day in (d(10, 4), d(11, 4), d(12, 4)):
        assert published(day) == [], day
    # Housekeeping of the job is not a change of the membership in the audit log.
    db.expire_all()
    changed = db.scalars(
        select(AuditLog).where(AuditLog.entity_type == "membership", AuditLog.action == "update")
    ).all()
    assert changed == []


def test_a_return_recorded_late_is_still_told_and_a_term_that_is_over_is_not(
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The coach records on 10.04 that the athlete came back on 06.04: however long ago
    the freeze ended, fewer days are left than the rule asks for and nobody was told."""
    home = club(admin_client, "Дім")
    plan = _plan(admin_client)
    child, parent = _family(app, admin_client, db, "Пізно", home, "latereturn")
    m = _membership(admin_client, child, plan, end_date=d(25).isoformat())
    over = _membership(admin_client, athlete(admin_client, "Минув", home), plan)
    _at(monkeypatch, d(18))
    late = _freeze(admin_client, m, d(18))
    gone = _freeze(admin_client, over, d(18))
    _rule(db, seed, user_ids=[seed.admin.id], days_before=7)
    events: list[MembershipExpiring] = []
    bus.subscribe(MembershipExpiring, events.append)
    for day in (d(18), d(6, 4), d(9, 4)):
        assert _scan(db, day) == 0, day
    _at(monkeypatch, d(10, 4))
    r = admin_client.patch(f"{API}/freezes/{late['id']}", json={"end_date": "2026-04-05"})
    assert r.status_code == 200, r.text
    assert _term(admin_client, m) == ("expiring", "2026-04-13", 19)
    # The other one: its freeze is given an end that leaves the term over. No old news.
    r = admin_client.patch(f"{API}/freezes/{gone['id']}", json={"end_date": "2026-03-20"})
    assert r.status_code == 200 and _term(admin_client, over)[:2] == ("expired", "2026-03-23")

    assert _scan(db, d(10, 4)) == 2  # the administrator and the parent, about the first only
    staff: set[str] = set()
    family: set[str] = set()
    (told,) = _new(db, seed.admin, staff)
    assert "Пізно" in told and "13.04.2026 (через 3 дні)" in told
    (told,) = _new(db, parent, family)
    assert "13.04.2026" in told and "через 3 дні" in told
    db.expire_all()
    assert daily_check(db, d(10, 4)) == 1
    assert (events[-1].membership_id, events[-1].end_date) == (m, d(13, 4))
    # Once, for the staff, the cabinet and the event; nothing after the last day.
    for day in (d(10, 4), d(11, 4), d(13, 4), d(14, 4)):
        assert _scan(db, day) == 0, day
        assert daily_check(db, day) == 0, day


def test_a_planned_freeze_without_a_last_day_silences_the_reminder_too(
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The date the arithmetic gives is already known to be wrong: it is not told."""
    home = club(admin_client, "Дім")
    child, parent = _family(app, admin_client, db, "Наперед", home, "planned")
    m = _membership(admin_client, child, _plan(admin_client))  # ends on the 20th
    f = _freeze(admin_client, m, d(15))  # entered on the 10th, to start on the 15th
    assert f["state"] == "planned" and _term(admin_client, m)[1] == "2026-03-20"
    _rule(db, seed, user_ids=[seed.admin.id], days_before=7)
    events: list[MembershipExpiring] = []
    bus.subscribe(MembershipExpiring, events.append)
    for day in (d(12), d(13), d(14), d(15), d(20), d(24)):
        assert _scan(db, day) == 0, day  # the 13th is seven days before the 20th
        assert daily_check(db, day) == 0, day
    # Ended on the 25th: ten frozen days, the last day is the 30th. Told once, then.
    _at(monkeypatch, d(25))
    assert admin_client.post(f"{API}/freezes/{f['id']}/end").status_code == 200
    assert _term(admin_client, m) == ("expiring", "2026-03-30", 10)
    assert _scan(db, d(25)) == 2
    (told,) = _new(db, seed.admin, set())
    assert "Наперед" in told and "30.03.2026 (через 5 днів)" in told
    (told,) = _new(db, parent, set())
    assert "30.03.2026" in told and "20.03.2026" not in told
    db.expire_all()
    assert daily_check(db, d(25)) == 1 and events[-1].end_date == d(30)
    assert _scan(db, d(26)) == 0 and daily_check(db, d(26)) == 0


# ---- a freeze nobody ended on the membership before -----------------------------------------


def test_a_forgotten_freeze_on_the_old_membership_does_not_take_over(
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = club(admin_client, "Дім")
    plan = _plan(admin_client)
    who = portal_athlete(admin_client, "Забутий", _born(20), home)
    cabinet = _join(app, _invite(admin_client, who, "self")["url"], "forgotten")
    old = _membership(admin_client, who, plan)  # 01.03 - 20.03
    _freeze(admin_client, old, d(5))  # and nobody ends it
    new = _membership(
        admin_client, who, plan, start_date=d(21).isoformat(), end_date=d(20, 4).isoformat()
    )
    _rule(db, seed, user_ids=[seed.admin.id], to_cabinets=False)
    report: dict[str, Any] = {
        "dataset": "athletes",
        "filters": {},
        "columns": ["last_name", "membership_status", "membership_until"],
    }

    def current() -> tuple[str, str]:
        (row,) = admin_client.get(API, params={"tab": "all"}).json()
        return row["id"], row["status"]

    # Before the new one starts the old one is frozen, and the sheet says so.
    _train(admin_client, home, {who: "present"}, d(10))
    assert _chips(admin_client, home, d(10)) == {"Абонемент заморожено": "sky"}
    # From 06.04 the old one would end after the new one by the arithmetic of its open
    # freeze (20.03 + 32 days). The new one stays the current one, everywhere.
    for day in (d(25), d(5, 4), d(6, 4), d(12, 4)):
        _at(monkeypatch, day)
        assert current() == (new, "active"), day
        assert "21.03.2026 – 20.04.2026" in _text(admin_client.get(f"/athletes/{who}").text)
        card = _text(cabinet.get("/my/payment").text)
        assert "21.03.2026 – 20.04.2026" in card and "Заморожено" not in card, day
        (row,) = admin_client.post("/api/v1/reports/run", json=report).json()["rows"]
        assert row["cells"][1] == "Активний" and "20.04.2026" in row["cells"][2], day
        # The athlete trains on the new membership: not "frozen" on the sheet.
        _train(admin_client, home, {who: "present"}, day)
        assert _chips(admin_client, home, day) == {}, day
    assert _get(admin_client, old)["status"] == "frozen"  # it is what it is, on its page
    # The reminder and the daily event are about the new one.
    assert _scan(db, d(16, 4)) == 0
    assert _scan(db, d(17, 4)) == 1
    (told,) = _mine(db, seed.admin)
    assert "Забутий" in told.title and "20.04.2026 (через 3 дні)" in told.body
    events: list[MembershipExpiring] = []
    bus.subscribe(MembershipExpiring, events.append)
    db.expire_all()
    assert daily_check(db, d(13, 4)) == 1
    assert (events[-1].membership_id, events[-1].end_date) == (new, d(20, 4))


# ---- "used up" around a freeze -------------------------------------------------------------------


def test_used_up_is_told_while_a_freeze_runs_and_again_after_trainings_came_back(
    admin_client: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = club(admin_client, "Дім")
    plan = _plan(admin_client, 2, "2 тренування")
    _rule(db, seed, user_ids=[seed.admin.id], to_cabinets=False)
    seen: set[str] = set()

    def told() -> list[str]:
        return [text.split(" | ")[0] for text in _new(db, seed.admin, seen)]

    # Used up on the 3rd and told.
    back = athlete(admin_client, "Повернули", home)
    again = _membership(admin_client, back, plan)
    _at(monkeypatch, d(3))
    for day in (d(2), d(3)):
        _train(admin_client, home, {back: "present"}, day)
    assert _scan(db, d(3)) == 1 and told() == ["🎫 Абонемент вичерпано: Повернули Тест"]
    # A freeze entered afterwards for those two days gives both trainings back.
    _at(monkeypatch, d(4))
    _freeze(admin_client, again, d(2), d(3))
    assert _numbers(admin_client, again) == (2, 0, 2, 0)

    # Somebody else: the sheets of the 2nd and the 3rd are filled in on the 4th, when a
    # freeze from the 4th is entered already. The state says "used up" (it comes before
    # "frozen"), so it is told now, not held back until it is stale.
    late = athlete(admin_client, "Пізно", home)
    m = _membership(admin_client, late, plan)
    _freeze(admin_client, m, d(4), d(18))
    for day in (d(2), d(3)):
        _train(admin_client, home, {late: "present"}, day, hour="19:00")
    assert _term(admin_client, m)[0] == "used_up"
    assert _scan(db, d(4)) == 1 and told() == ["🎫 Абонемент вичерпано: Пізно Тест"]
    assert _scan(db, d(5)) == 0

    # The first one uses the two trainings up again on the 10th: that is news again.
    _at(monkeypatch, d(10))
    for day in (d(9), d(10)):
        _train(admin_client, home, {back: "present"}, day)
    assert _term(admin_client, again)[0] == "used_up"
    assert _scan(db, d(10)) == 1 and told() == ["🎫 Абонемент вичерпано: Повернули Тест"]
    assert _scan(db, d(10)) == 0 and _scan(db, d(11)) == 0


# ---- the club switch ---------------------------------------------------------------------------


def test_the_club_switch_is_declared_for_the_administrator(
    admin_client: TestClient, coach_client: TestClient
) -> None:
    listed = {o["key"]: o for o in admin_client.get(OPTIONS).json()}
    option = listed["membership.freeze"]
    assert (option["kind"], option["value"], option["default"]) == ("bool", True, True)
    assert option["label"] == "Заморожування абонементів" and option["group"] == "Абонементи"
    assert option["hint"].startswith(
        "Стосується тих, хто веде абонементи (адміністратор і тренери)"
    )
    page = admin_client.get("/admin/options").text
    assert 'data-option="membership.freeze"' in page and "Заморожування абонементів" in page
    assert (
        coach_client.put(OPTIONS, json={"key": "membership.freeze", "value": False}).status_code
        == 403
    )
    assert coach_client.get("/admin/options").status_code == 403


def test_with_freezing_off_nothing_is_added_corrected_or_removed(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    plan = _plan(admin_client)
    m = _membership(admin_client, athlete(admin_client, "Вимкнено", home), plan)
    past = _freeze(admin_client, m, d(3), d(4), "Хвороба")
    running = _freeze(admin_client, m, d(8))
    removed = _freeze(admin_client, m, d(6), d(6))
    assert admin_client.delete(f"{API}/freezes/{removed['id']}").status_code == 204
    bare = _membership(admin_client, athlete(admin_client, "Без періодів", home), plan)
    set_level(admin_client, seed, "membership", "write")
    _switch(admin_client, False)

    # The periods stay in force and stay visible; a running one can still be ended.
    assert _term(admin_client, m) == ("frozen", "2026-03-24", 4)
    for client in (admin_client, coach_client):
        page = client.get(f"/membership/{m}").text
        text = _text(page)
        assert "03.03.2026 – 04.03.2026 · 2 дні · Хвороба" in text
        assert "з 08.03.2026, без дати завершення · 2 дні Триває" in text
        assert (
            "Заморожування в клубі вимкнено. Внесені періоди й далі подовжують абонемент." in text
        )
        assert "data-freeze-end" in page and "Завершити заморожування" in page
        # No way to add, correct or remove.
        assert "data-freeze-add" not in page and '<details class="group"' not in page
        assert (
            "/delete" not in page[page.index("data-freeze-card") : page.index("data-freeze-total")]
        )
        assert f'action="/membership/{m}/freezes"' not in page
        assert f'action="/membership/freezes/{past["id"]}"' not in page
        # A membership without periods has no freeze card at all.
        assert "data-freeze-card" not in client.get(f"/membership/{bare}").text

    # The server refuses what the page hides: forms and the API, coach and administrator.
    form = {"start_date": "2026-03-06", "end_date": "2026-03-06"}
    for client in (admin_client, coach_client):
        r = client.post(f"/membership/{m}/freezes", data=form, follow_redirects=False)
        assert r.status_code == 422 and OFF_TEXT in r.text
        r = client.post(f"/membership/freezes/{past['id']}", data=form, follow_redirects=False)
        assert r.status_code == 422 and OFF_TEXT in r.text
        r = client.post(f"{API}/{m}/freezes", json=form)
        assert r.status_code == 422 and r.json()["errors"] == OFF
        r = client.patch(f"{API}/freezes/{past['id']}", json={"reason": "Інше"})
        assert r.status_code == 422 and r.json()["errors"] == OFF
        r = client.post(f"{API}/{bare}/freezes", json=form)
        assert r.status_code == 422 and r.json()["errors"] == OFF
    r = admin_client.post(f"/membership/freezes/{past['id']}/delete", follow_redirects=False)
    assert r.status_code == 303 and OFF_TEXT in admin_client.get(r.headers["location"]).text
    r = admin_client.delete(f"{API}/freezes/{past['id']}")
    assert r.status_code == 422 and r.json()["errors"] == OFF
    r = admin_client.post(f"/api/v1/admin/trash/membership_freeze/{removed['id']}/restore")
    assert r.status_code == 422 and r.json()["detail"]["errors"] == OFF
    assert _periods(admin_client, m) == [("2026-03-03", "2026-03-04"), ("2026-03-08", None)]
    assert db.scalars(select(MembershipFreeze.reason)).all().count("Інше") == 0

    # Ending works, for the coach too: or the membership would be frozen for ever.
    r = coach_client.post(f"/membership/freezes/{running['id']}/end", follow_redirects=False)
    assert r.status_code == 303
    assert _periods(admin_client, m) == [("2026-03-03", "2026-03-04"), ("2026-03-08", "2026-03-09")]
    assert _term(admin_client, m) == ("active", "2026-03-24", 4)  # the frozen days are kept
    assert "data-freeze-end" not in admin_client.get(f"/membership/{m}").text

    # Switched on again: everything is back.
    _switch(admin_client, True)
    assert "data-freeze-add" in coach_client.get(f"/membership/{bare}").text
    assert coach_client.post(f"{API}/{bare}/freezes", json=form).status_code == 201
    r = admin_client.post(f"/api/v1/admin/trash/membership_freeze/{removed['id']}/restore")
    assert r.status_code == 204, r.text
    assert len(_periods(admin_client, m)) == 3


# ---- who may -----------------------------------------------------------------------------------


def test_a_coach_needs_the_right_to_change_memberships_and_never_deletes(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    north = club(admin_client, "Північ", [seed.coach.id])
    south = club(admin_client, "Південь")
    plan = _plan(admin_client)
    mine = _membership(admin_client, athlete(admin_client, "Свій", north), plan)
    foreign = _membership(admin_client, athlete(admin_client, "Чужий", south), plan)
    f = _freeze(admin_client, mine, d(5), d(6), "Збори")
    other = _freeze(admin_client, foreign, d(5))
    form = {"start_date": "2026-03-12", "end_date": "2026-03-13"}

    def refused(code: int, target: str = mine, period: str = f["id"]) -> None:
        calls = [
            coach_client.post(f"/membership/{target}/freezes", data=form, follow_redirects=False),
            coach_client.post(f"/membership/freezes/{period}", data=form, follow_redirects=False),
            coach_client.post(f"/membership/freezes/{period}/end", follow_redirects=False),
            coach_client.post(f"{API}/{target}/freezes", json=form),
            coach_client.patch(f"{API}/freezes/{period}", json=form),
            coach_client.post(f"{API}/freezes/{period}/end"),
        ]
        assert [r.status_code for r in calls] == [code] * 6

    # No right at all: nothing, not even the page.
    refused(403)
    assert coach_client.get(f"{API}/{mine}/freezes").status_code == 403
    # Read: the history, the state and both dates, and not one control.
    set_level(admin_client, seed, "membership", "read")
    page = coach_client.get(f"/membership/{mine}").text
    assert "05.03.2026 – 06.03.2026 · 2 дні · Збори" in _text(page)
    assert "без заморожування — до 20.03.2026" in _text(page)
    card = page[page.index("data-freeze-card") : page.index("data-freeze-total")]
    assert "<form" not in card and "<details" not in card and "<button" not in card
    assert [x["id"] for x in coach_client.get(f"{API}/{mine}/freezes").json()] == [f["id"]]
    refused(403)
    assert _periods(admin_client, mine) == [("2026-03-05", "2026-03-06")]
    # Another member club's membership does not exist for the coach, with any right.
    set_level(admin_client, seed, "membership", "write")
    refused(404, foreign, other["id"])
    assert coach_client.get(f"{API}/{foreign}/freezes").status_code == 404
    assert coach_client.delete(f"{API}/freezes/{other['id']}").status_code in (403, 404)
    assert _periods(admin_client, foreign) == [("2026-03-05", None)]

    # Write: add, correct, end. Never delete.
    page = coach_client.get(f"/membership/{mine}").text
    assert "data-freeze-add" in page and '<details class="group"' in page
    assert "/delete" not in page[page.index("data-freeze-card") : page.index("data-freeze-total")]
    made = coach_client.post(f"{API}/{mine}/freezes", json={"start_date": "2026-03-09"})
    assert made.status_code == 201, made.text
    r = coach_client.patch(f"{API}/freezes/{f['id']}", json={"reason": "Збори в Києві"})
    assert r.status_code == 200 and r.json()["reason"] == "Збори в Києві"
    assert coach_client.delete(f"{API}/freezes/{f['id']}").status_code == 403
    r = coach_client.post(f"/membership/freezes/{f['id']}/delete", follow_redirects=False)
    assert r.status_code == 403
    assert len(_periods(admin_client, mine)) == 2
    r = coach_client.post(f"{API}/freezes/{made.json()['id']}/end")
    assert r.status_code == 200 and r.json()["end_date"] == "2026-03-09"
    # Ending a freeze the coach made by mistake today takes it away (it froze nothing);
    # it is in the administrator's trash and comes back from there.
    slip = coach_client.post(f"{API}/{mine}/freezes", json={"start_date": "2026-03-10"}).json()
    r = coach_client.post(f"/membership/freezes/{slip['id']}/end", follow_redirects=False)
    assert r.status_code == 303 and len(_periods(admin_client, mine)) == 2
    assert coach_client.get("/api/v1/admin/trash").status_code == 403
    (item,) = _trash(admin_client)
    assert item["id"] == slip["id"] and item["restorable"] and "Свій" in item["title"]
    assert item["deleted_by"] == seed.coach.display_name
    _at(monkeypatch, d(11))
    r = admin_client.post(f"/api/v1/admin/trash/membership_freeze/{slip['id']}/restore")
    assert r.status_code == 204 and _term(admin_client, mine)[0] == "frozen"


def test_a_coach_who_may_only_propose_sends_change_requests(
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    a1 = athlete(admin_client, "Пропозиція", home)
    m = _membership(admin_client, a1, _plan(admin_client))
    set_level(admin_client, seed, "membership", "propose")

    def approve(change_id: str, expect: int = 200) -> Any:
        r = admin_client.post(f"/api/v1/changes/{change_id}/approve", json={"note": ""})
        assert r.status_code == expect, r.text
        return r

    # The same forms, with the line that says where the change goes.
    card = coach_client.get(f"/membership/{m}").text
    card = card[card.index("data-freeze-card") :]
    assert "data-freeze-add" in card
    assert "Зміну буде надіслано адміністратору на погодження." in card
    # A new period: nothing changes until the administrator approves.
    form = {"start_date": "2026-03-05", "end_date": "2026-03-08", "reason": "Збори"}
    r = coach_client.post(f"/membership/{m}/freezes", data=form, follow_redirects=False)
    assert r.status_code == 303
    assert (
        "Зміну надіслано адміністратору на погодження." in coach_client.get(f"/membership/{m}").text
    )
    assert _get(admin_client, m)["freezes"] == [] and _term(admin_client, m)[1] == "2026-03-20"
    change = db.scalars(select(ChangeRequest)).one()
    assert (change.entity_type, change.action) == ("membership_freeze", "create")
    assert change.payload == {"membership_id": m, **form}
    shown = admin_client.get(f"/changes/{change.id}").text
    for text in ("Заморожування абонемента", "Пропозиція", "Від", "До (включно)", "Причина"):
        assert text in shown, text
    assert "05.03.2026" in shown and "08.03.2026" in shown and "Збори" in shown
    assert "Місячний, 01.03.2026 – 20.03.2026" in shown  # which membership
    approve(change.id)
    (made,) = _get(admin_client, m)["freezes"]
    assert (made["start_date"], made["end_date"], made["reason"]) == tuple(form.values())
    assert _term(admin_client, m)[1] == "2026-03-24"

    # What is refused directly is refused as a proposal; an unchanged save asks nothing.
    r = coach_client.post(f"{API}/{m}/freezes", json={"start_date": "2026-03-08"})
    assert r.status_code == 422 and "start_date" in r.json()["errors"]
    assert coach_client.patch(f"{API}/freezes/{made['id']}", json=form).status_code == 200
    # A correction: only what changes is asked for.
    r = coach_client.patch(f"{API}/freezes/{made['id']}", json={"end_date": "2026-03-09"})
    assert r.status_code == 202, r.text
    asked = admin_client.get(f"/api/v1/changes/{r.json()['change_id']}").json()
    assert (asked["action"], asked["payload"]) == ("update", {"end_date": "2026-03-09"})
    assert _term(admin_client, m)[1] == "2026-03-24"
    approve(asked["id"])
    assert _term(admin_client, m)[1] == "2026-03-25"
    assert coach_client.delete(f"{API}/freezes/{made['id']}").status_code == 403

    # The approval checks again: another period took the days meanwhile.
    r = coach_client.post(f"{API}/{m}/freezes", json={"start_date": "2026-03-14"})
    assert r.status_code == 202
    blocker = _freeze(admin_client, m, d(13), d(16))
    refused = approve(r.json()["change_id"], expect=422)
    assert "membership.error.freeze_overlap" in refused.text
    assert admin_client.delete(f"{API}/freezes/{blocker['id']}").status_code == 204
    approve(r.json()["change_id"])
    # Ending by proposal: the last frozen day is the day before the coach asked.
    (_, opened) = _get(admin_client, m)["freezes"]
    _at(monkeypatch, d(16))
    r = coach_client.post(f"/membership/freezes/{opened['id']}/end", follow_redirects=False)
    assert r.status_code == 303 and _get(admin_client, m)["frozen"] is True
    ending = db.scalars(select(ChangeRequest).where(ChangeRequest.action == "end")).one()
    assert ending.payload == {"end_date": "2026-03-15"}
    # With freezing switched off a new period is not approved, the end of one is.
    r = coach_client.post(f"{API}/{m}/freezes", json={"start_date": "2026-03-30"})
    assert r.status_code == 422  # nothing can follow a period that is still open
    waiting = coach_client.patch(f"{API}/freezes/{made['id']}", json={"reason": "Табір"})
    assert waiting.status_code == 202
    _switch(admin_client, False)
    assert OFF["_"] in approve(waiting.json()["change_id"], expect=422).text
    _at(monkeypatch, d(20))  # approved four days later: the 15th stays the last frozen day
    approve(ending.id)
    assert _periods(admin_client, m)[-1] == ("2026-03-14", "2026-03-15")
    assert _get(admin_client, m)["frozen"] is False


def _old_request(
    db: Session, seed: Seed, action: str, payload: dict[str, Any], entity_id: str | None = None
) -> str:
    """A change request as the version before the periods stored it: with the flag."""
    old = ChangeRequest(
        club_id=seed.club.id,
        entity_type="membership",
        entity_id=entity_id,
        action=action,
        payload=payload,
        before={"frozen": not payload["frozen"]} if entity_id else {},
        status="pending",
        requested_by=seed.coach.id,
        requested_by_name="Coach",
        requested_at=utcnow(),
    )
    db.add(old)
    db.commit()
    return str(old.id)


def test_a_request_from_before_the_periods_is_refused_with_the_reason(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім")
    m = _membership(admin_client, athlete(admin_client, "Давній", home), _plan(admin_client))
    old = _old_request(db, seed, "update", {"frozen": True}, m)
    r = admin_client.post(f"/api/v1/changes/{old}/approve", json={"note": ""})
    assert r.status_code == 422 and "membership.error.freeze_old_request" in r.text
    assert _get(admin_client, m)["frozen"] is False
    r = admin_client.post(f"/api/v1/changes/{old}/reject", json={"note": "Заморозьте на сторінці"})
    assert r.status_code == 200, r.text


def test_new_memberships_proposed_before_the_periods_can_be_approved(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """Every membership proposed by the version before carried ``frozen: false``."""
    home = club(admin_client, "Дім")
    plan = _plan(admin_client)

    def proposed(last: str, frozen: bool, start: date = START, end: date = END) -> tuple[str, str]:
        who = athlete(admin_client, last, home)
        payload = {
            "athlete_id": who,
            "plan_id": plan,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "price": "900",
            "note": None,
            "frozen": frozen,
        }
        return who, _old_request(db, seed, "create", payload)

    def approve(change_id: str, expect: int = 200) -> Any:
        r = admin_client.post(f"/api/v1/changes/{change_id}/approve", json={"note": ""})
        assert r.status_code == expect, r.text
        return r

    def issued(who: str) -> dict[str, Any] | None:
        rows = admin_client.get(API, params={"tab": "all"}).json()
        found = [x["id"] for x in rows if x["athlete_id"] == who]
        return _get(admin_client, found[0]) if found else None

    # Not frozen (all of them but a few): the membership is issued, without a freeze.
    who, change = proposed("Звичайна", False)
    approve(change)
    got = issued(who)
    assert got is not None and (got["status"], got["freezes"]) == ("active", [])
    assert (got["start_date"], got["end_date"]) == ("2026-03-01", "2026-03-20")

    # Asked for frozen: issued with a freeze without a last day from today, which is
    # what the upgrade made of the flag on the memberships that existed.
    who, change = proposed("Заморожена", True)
    approve(change)
    got = issued(who)
    assert got is not None and (got["status"], got["frozen_until"]) == ("frozen", None)
    assert [(f["start_date"], f["end_date"]) for f in got["freezes"]] == [("2026-03-10", None)]
    # A term that is still to come: from its first day. A term that is over: no freeze.
    who, change = proposed("Майбутня", True, d(15), d(14, 4))
    approve(change)
    got = issued(who)
    assert got is not None and got["status"] == "upcoming"
    assert [(f["start_date"], f["state"]) for f in got["freezes"]] == [("2026-03-15", "planned")]
    who, change = proposed("Минула", True, d(1, 2), d(28, 2))
    approve(change)
    got = issued(who)
    assert got is not None and (got["status"], got["freezes"]) == ("expired", [])

    # With freezing switched off a frozen one is refused and says why; nothing is made.
    who, change = proposed("Вимкнено", True)
    _switch(admin_client, False)
    assert OFF["_"] in approve(change, expect=422).text
    assert issued(who) is None
    who_plain, plain = proposed("Вимкнено звичайна", False)
    approve(plain)  # the flag set to "no" asks for no freeze: the switch does not matter
    assert issued(who_plain) is not None
    _switch(admin_client, True)
    approve(change)
    got = issued(who)
    assert got is not None and got["status"] == "frozen"


def test_an_old_request_to_unfreeze_ends_the_running_freeze(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім")
    m = _membership(admin_client, athlete(admin_client, "Розморозити", home), _plan(admin_client))
    _freeze(admin_client, m, d(5))  # what the upgrade made of the flag
    change = _old_request(db, seed, "update", {"frozen": False, "note": "Повернувся"}, m)
    r = admin_client.post(f"/api/v1/changes/{change}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    got = _get(admin_client, m)
    assert (got["status"], got["frozen"], got["note"]) == ("active", False, "Повернувся")
    assert _periods(admin_client, m) == [("2026-03-05", "2026-03-09")]  # yesterday the last day
    # Nothing runs: the rest of the request is applied, the periods stay as they are.
    change = _old_request(db, seed, "update", {"frozen": False, "note": "Ще раз"}, m)
    r = admin_client.post(f"/api/v1/changes/{change}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    assert _get(admin_client, m)["note"] == "Ще раз"
    assert _periods(admin_client, m) == [("2026-03-05", "2026-03-09")]


# ---- the cabinet -------------------------------------------------------------------------------


def test_the_cabinet_sees_the_freeze_and_cannot_make_one(
    app: FastAPI, admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    south = club(admin_client, "Південь")
    own = portal_athlete(admin_client, "Власний", _born(20), south)
    neighbour = portal_athlete(admin_client, "Сусідній", _born(21), south)
    plan = _plan(admin_client)
    m = _membership(admin_client, own, plan)
    f = _freeze(admin_client, m, d(5), d(18), "Травма коліна")
    theirs = _membership(admin_client, neighbour, plan)
    _freeze(admin_client, theirs, d(9))
    cabinet = _join(app, _invite(admin_client, own, "self")["url"], "frozen")

    page = cabinet.get("/my/payment").text
    text = _text(page)
    assert "Заморожений" in text
    assert "Заморожено до 18.03.2026 включно · з 05.03.2026" in text
    assert "01.03.2026 – 03.04.2026 з урахуванням заморожування" in text
    # Not the staff's note, not the neighbour's freeze, no way into the staff's pages.
    assert "Травма" not in page and "дата завершення не визначена" not in page
    assert "/membership" not in page and "data-freeze" not in page and "Заморозити" not in page
    form = {"start_date": "2026-03-19", "end_date": "2026-03-19"}
    for call in (
        cabinet.post(f"/membership/{m}/freezes", data=form, follow_redirects=False),
        cabinet.post(f"/membership/freezes/{f['id']}", data=form, follow_redirects=False),
        cabinet.post(f"/membership/freezes/{f['id']}/end", follow_redirects=False),
        cabinet.post(f"{API}/{m}/freezes", json=form),
        cabinet.patch(f"{API}/freezes/{f['id']}", json=form),
        cabinet.post(f"{API}/freezes/{f['id']}/end"),
        cabinet.delete(f"{API}/freezes/{f['id']}"),
        cabinet.get(f"{API}/{m}/freezes"),
    ):
        assert call.status_code in (303, 403, 404), call.request.url
    assert _periods(admin_client, m) == [("2026-03-05", "2026-03-18")]

    # After the freeze: the longer term stays, the line about the freeze goes.
    _at(monkeypatch, d(19))
    text = _text(cabinet.get("/my/payment").text)
    assert "Заморожено" not in text and "Активний" in text
    assert "01.03.2026 – 03.04.2026 з урахуванням заморожування" in text
    # An open freeze says that its end is not known.
    _freeze(admin_client, m, d(19))
    assert "Заморожено, дата завершення не визначена · з 19.03.2026" in _text(
        cabinet.get("/my/payment").text
    )


# ---- the trash and the audit log ---------------------------------------------------------------


def test_a_removed_period_is_in_the_trash_and_comes_back_if_it_still_fits(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім")
    m = _membership(admin_client, athlete(admin_client, "Кошик", home), _plan(admin_client))
    f = _freeze(admin_client, m, d(5), d(8), "Травма")
    r = admin_client.post(f"/membership/freezes/{f['id']}/delete", follow_redirects=False)
    assert r.status_code == 303
    assert "Період заморожування видалено." in admin_client.get(r.headers["location"]).text
    assert _term(admin_client, m) == ("active", "2026-03-20", 0)
    (item,) = _trash(admin_client)
    assert item["kind"] == "membership_freeze" and item["restorable"] is True
    assert item["title"] == "Кошик Тест · 05.03.2026 – 08.03.2026 · Травма"
    assert 'data-trash-item="membership_freeze"' in admin_client.get("/admin/trash").text

    # Another period took its days meanwhile: it does not come back over it.
    blocker = _freeze(admin_client, m, d(7), d(9))
    restore = f"/api/v1/admin/trash/membership_freeze/{f['id']}/restore"
    r = admin_client.post(restore)
    assert r.status_code == 422
    assert r.json()["detail"]["errors"] == {"_": "membership.error.freeze_overlap"}
    assert admin_client.delete(f"{API}/freezes/{blocker['id']}").status_code == 204
    # While its membership is deleted it stays in the trash, and comes back after it.
    assert admin_client.delete(f"{API}/{m}").status_code == 204
    blocked = {i["id"]: i["restorable"] for i in _trash(admin_client)}
    assert blocked == {f["id"]: False, blocker["id"]: False}
    assert admin_client.post(restore).status_code == 422
    assert admin_client.post(f"{API}/{m}/restore").status_code == 200
    assert admin_client.post(restore).status_code == 204
    assert _term(admin_client, m) == ("active", "2026-03-24", 4)
    assert [i["id"] for i in _trash(admin_client)] == [blocker["id"]]

    # Every change of a period is in the audit log, with who made it.
    admin_client.patch(f"{API}/freezes/{f['id']}", json={"end_date": "2026-03-09"})
    db.expire_all()
    rows = db.scalars(
        select(AuditLog)
        .where(AuditLog.entity_type == "membership_freeze", AuditLog.entity_id == f["id"])
        .order_by(AuditLog.created_at, AuditLog.id)
    ).all()
    assert [r.action for r in rows] == ["create", "delete", "restore", "update"]
    assert {r.actor_id for r in rows} == {seed.admin.id}
    assert rows[0].changes and rows[0].changes["start_date"][1] == "2026-03-05"
    assert rows[-1].changes == {"end_date": ["2026-03-08", "2026-03-09"]}


# ---- renewing, the demo data -------------------------------------------------------------------


def test_renewing_follows_the_end_with_the_freeze_and_carries_no_freeze(
    admin_client: TestClient,
) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Продовжує", home)
    plan = _plan(admin_client)
    old = _membership(admin_client, a1, plan)
    _freeze(admin_client, old, d(5), d(18))
    page = admin_client.get("/membership/new", params={"renew": old})
    assert 'name="start_date" value="2026-04-04"' in page.text  # the day after 03.04
    assert 'name="frozen"' not in page.text  # no switch in the form any more
    assert "data-renew-open-freeze" not in page.text  # the freeze is over: nothing to warn of
    assert 'name="frozen"' not in admin_client.get(f"/membership/{old}").text
    form = {"athlete_id": a1, "plan_id": plan, "start_date": "2026-04-04"}
    r = admin_client.post("/membership/new", data=form, follow_redirects=False)
    assert r.status_code == 303, r.text
    new = _get(admin_client, r.headers["location"].rsplit("/", 1)[-1])
    assert (new["freezes"], new["frozen"], new["frozen_days"]) == ([], False, 0)
    assert new["effective_end_date"] == new["end_date"]
    assert admin_client.post(API, json={**form, "frozen": True}).status_code == 422


def test_renewing_while_a_freeze_has_no_last_day_warns_that_the_start_moves(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = club(admin_client, "Дім")
    a1 = athlete(admin_client, "Не завершили", home)
    plan = _plan(admin_client)
    old = _membership(admin_client, a1, plan)
    assert "data-renew-open-freeze" not in admin_client.get(f"/membership/new?renew={old}").text
    f = _freeze(admin_client, old, d(5))  # five frozen days so far: it ends on the 25th

    def form_page() -> tuple[str, str]:
        page = admin_client.get("/membership/new", params={"renew": old}).text
        start = re.search(r'name="start_date" value="([^"]*)"', page)
        assert start
        return start.group(1), page

    start, page = form_page()
    assert start == "2026-03-26"
    warning = re.search(r"<div[^>]*data-renew-open-freeze[^>]*>(.*?)</div>", page, re.S)
    assert warning and "alert-warning" in warning.group(0)
    assert _text(warning.group(1)).startswith("Заморожування попереднього абонемента не завершено.")
    assert f'href="/membership/{old}"' in warning.group(1)  # the way back to end it
    # Nobody is stopped: the form is there and saves.
    assert 'name="plan_id"' in page and 'type="submit"' in page
    _at(monkeypatch, d(11))
    assert form_page()[0] == "2026-03-27"  # what the warning is about
    # A plain new membership and a renewal after the freeze is ended carry no warning.
    assert "data-renew-open-freeze" not in admin_client.get("/membership/new").text
    assert admin_client.post(f"{API}/freezes/{f['id']}/end").status_code == 200
    start, page = form_page()
    assert start == "2026-03-27" and "data-renew-open-freeze" not in page
    _at(monkeypatch, d(12))
    assert form_page()[0] == "2026-03-27"  # and the start stays
    form = {"athlete_id": a1, "plan_id": plan, "start_date": start}
    r = admin_client.post("/membership/new", data=form, follow_redirects=False)
    assert r.status_code == 303, r.text


def test_demo_data_has_a_frozen_membership_with_a_period(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім")
    for i in range(8):
        athlete(admin_client, f"Демо{i}", home)
    actor = Actor(seed.admin.id, "seed", seed.club.id, Role.ADMIN)
    bind_actor(db, actor)
    ctx = ClubContext(club_id=seed.club.id, actor=actor)
    seed_attendance(db, ctx, 8)
    seed_membership(db, ctx, 8)
    db.commit()
    memberships = db.scalars(select(Membership)).all()
    frozen = [m for m in memberships if m.freezes]
    assert frozen and any(f.end_date is None for m in frozen for f in m.freezes)
    for m in frozen:  # every seeded period keeps the rules
        assert domain.check_spans(domain.spans(m), m.start_date, m.end_date) is None
    assert admin_client.get("/membership").status_code == 200


# ---- the migration -----------------------------------------------------------------------------


def _config(tmp_path: Path) -> tuple[Any, Path]:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    path = Path(str(cfg.get_main_option("sqlalchemy.url")).removeprefix("sqlite:///"))
    return cfg, path


NOW = "2026-01-01 00:00:00"


def _flagged_memberships(path: Path) -> None:
    """A database of the release before: memberships with and without the flag."""
    with sqlite3.connect(path) as c:
        for club_id in ("C1", "C2"):
            c.execute(
                "INSERT INTO club (id, name, slug, settings, created_at, updated_at)"
                " VALUES (?, ?, ?, '{}', ?, ?)",
                (club_id, club_id, club_id.lower(), NOW, NOW),
            )
        c.execute(
            "INSERT INTO athlete (id, club_id, first_name, last_name, birth_date, status,"
            " consent_given, search_text, sort_name, created_at, updated_at)"
            " VALUES ('A1', 'C1', 'Ivan', 'Bilyk', '2000-01-01', 'active', 0, 'x', 'x', ?, ?)",
            (NOW, NOW),
        )
        c.execute(
            "INSERT INTO membership_plan (id, club_id, name, price, currency, duration_months,"
            " is_active, sort_order, created_at, updated_at)"
            " VALUES ('P1', 'C1', 'Month', 900, 'UAH', 1, 1, 1, ?, ?)",
            (NOW, NOW),
        )
        rows = [
            ("FROZEN", "2026-03-01", "2026-03-20", 1, None),  # the flag: an open period
            ("PLAIN", "2026-03-01", "2026-03-20", 0, None),  # no flag: nothing
            ("LASTDAY", "2026-02-10", "2026-03-10", 1, None),  # flagged on its last day
            ("OVER", "2026-01-01", "2026-01-31", 1, None),  # flagged, the term is over
            ("AHEAD", "2026-04-01", "2026-04-30", 1, None),  # flagged, not started yet
            ("DELETED", "2026-03-01", "2026-03-20", 1, NOW),  # in the trash: may come back
        ]
        for mid, start, end, flag, deleted in rows:
            c.execute(
                "INSERT INTO membership (id, club_id, athlete_id, plan_id, start_date, end_date,"
                " price, currency, frozen, sessions_before, created_at, updated_at, deleted_at)"
                " VALUES (?, 'C1', 'A1', 'P1', ?, ?, 900, 'UAH', ?, 0, ?, ?, ?)",
                (mid, start, end, flag, NOW, NOW, deleted),
            )


def test_migration_turns_the_flag_into_an_open_period(tmp_path: Path) -> None:
    cfg, path = _config(tmp_path)
    command.upgrade(cfg, "core_0010")
    command.upgrade(cfg, "membership_0002")
    _flagged_memberships(path)

    # The day of the upgrade is named here; without it every club is asked its today
    # (the next test).
    cfg.attributes["membership.upgrade_day"] = TODAY
    command.upgrade(cfg, "heads")

    with sqlite3.connect(path) as c:
        periods = {
            mid: (start, end, reason, deleted, club_id)
            for mid, start, end, reason, deleted, club_id in c.execute(
                "SELECT membership_id, start_date, end_date, reason, deleted_at, club_id"
                " FROM membership_freeze"
            )
        }
        columns = {row[1] for row in c.execute('PRAGMA table_info("membership")')}
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        ids = [row[0] for row in c.execute("SELECT id FROM membership_freeze")]
    # From the day of the upgrade, open: nothing is extended for the past. A membership
    # that is over gets none (it is expired now); one that has not started is frozen
    # from its first day.
    opened = ("2026-03-10", None, None, None, "C1")
    assert periods == {
        "FROZEN": opened,
        "LASTDAY": opened,
        "AHEAD": ("2026-04-01", None, None, None, "C1"),
        "DELETED": opened,
    }
    assert "frozen" not in columns  # the flag is gone
    assert len(set(ids)) == 4 and all(len(i) == 26 for i in ids)

    # What the application makes of them on that day.
    engine = create_engine(f"sqlite:///{path}")
    with Session(engine) as session:
        state = {
            m.id: (domain.status(m, TODAY).value, domain.ends_on(m, TODAY).isoformat())
            for m in session.scalars(select(Membership))
        }
    assert state["FROZEN"] == ("frozen", "2026-03-20")
    assert state["PLAIN"] == ("active", "2026-03-20")
    assert state["LASTDAY"] == ("frozen", "2026-03-10")
    assert state["OVER"] == ("expired", "2026-01-31")
    with Session(engine) as session:
        frozen = session.get(Membership, "FROZEN")
        assert frozen is not None
        later = TODAY + timedelta(days=30)
        assert (domain.status(frozen, later).value, domain.ends_on(frozen, later)) == (
            "frozen",
            d(19, 4),
        )
    engine.dispose()

    # Back to the release before: an open period is the flag again.
    command.downgrade(cfg, "membership@membership_0002")
    with sqlite3.connect(path) as c:
        flags = dict(c.execute("SELECT id, frozen FROM membership"))
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert flags == {"FROZEN": 1, "PLAIN": 0, "LASTDAY": 1, "OVER": 0, "AHEAD": 1, "DELETED": 1}
    assert "membership_freeze" not in tables


def test_the_day_of_the_upgrade_is_each_clubs_own(tmp_path: Path) -> None:
    cfg, path = _config(tmp_path)
    command.upgrade(cfg, "heads")
    spec = importlib.util.spec_from_file_location("membership_0003_freeze", MIGRATION)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with sqlite3.connect(path) as c:
        for club_id in ("C1", "C2", "C3"):
            c.execute(
                "INSERT INTO club (id, name, slug, settings, created_at, updated_at)"
                " VALUES (?, ?, ?, '{}', ?, ?)",
                (club_id, club_id, club_id.lower(), NOW, NOW),
            )
        for club_id, value in (("C2", '"Pacific/Kiritimati"'), ("C3", '"No/Such_Zone"')):
            c.execute(
                "INSERT INTO club_option (id, club_id, key, value, updated_at)"
                " VALUES (?, ?, 'core.timezone', ?, ?)",
                (f"O{club_id}", club_id, value, NOW),
            )
    engine = create_engine(f"sqlite:///{path}")
    moment = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)  # noon in UTC, 02:00 on Kiritimati
    with engine.connect() as bind:
        day_of = migration.club_days(bind, moment)
        # The installation's zone, the club's own (already the 11th there), and the
        # installation's again for a zone that does not exist.
        assert [day_of(c) for c in ("C1", "C2", "C3")] == [d(10), d(11), d(10)]
        # And the periods are made with that day.
        bind.exec_driver_sql("ALTER TABLE membership ADD COLUMN frozen BOOLEAN NOT NULL DEFAULT 0")
        bind.exec_driver_sql(
            "INSERT INTO athlete (id, club_id, first_name, last_name, birth_date, status,"
            " consent_given, search_text, sort_name, created_at, updated_at)"
            " VALUES ('A2', 'C2', 'I', 'B', '2000-01-01', 'active', 0, 'x', 'x', ?, ?)",
            (NOW, NOW),
        )
        bind.exec_driver_sql(
            "INSERT INTO membership_plan (id, club_id, name, price, currency, duration_months,"
            " is_active, sort_order, created_at, updated_at)"
            " VALUES ('P2', 'C2', 'Month', 900, 'UAH', 1, 1, 1, ?, ?)",
            (NOW, NOW),
        )
        bind.exec_driver_sql(
            "INSERT INTO membership (id, club_id, athlete_id, plan_id, start_date, end_date,"
            " price, currency, frozen, sessions_before, created_at, updated_at)"
            " VALUES ('M2', 'C2', 'A2', 'P2', '2026-03-01', '2026-03-20', 900, 'UAH', 1, 0, ?, ?)",
            (NOW, NOW),
        )
        assert migration.flags_to_periods(bind, day_of) == 1
        made = bind.exec_driver_sql(
            "SELECT membership_id, start_date, end_date FROM membership_freeze"
        ).all()
        assert [tuple(row) for row in made] == [("M2", "2026-03-11", None)]
    engine.dispose()
