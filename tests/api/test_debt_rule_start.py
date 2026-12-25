"""From which day a rule about debts reminds: switched on, it takes the debts whose
reminder day is that day or later; the ones missed before it only when the person asked for
them, knowing how many people would hear. The clock is the ``now`` of the scan."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.modules.notifications import delivery
from app.modules.notifications.models import Delivery, ReminderRule
from tests.api.conftest_b import athlete, club, set_level
from tests.api.test_cabinet_reminders import TODAY, _now
from tests.api.test_membership_money import API, _m, _pay, _plan
from tests.api.test_notifications import RULES
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.conftest import Seed, page_csrf

LATE = (0, 1, 10, 31, 32)
DAYS_AFTER = 3


def _scan(db: Session, day: date = TODAY) -> int:
    db.expire_all()
    return delivery.daily_scan(db, "Europe/Kyiv", _now(day=day))


def _told(db: Session) -> list[str]:
    """Whom the queue names, by surname."""
    db.expire_all()
    titles = db.scalars(select(Delivery.title)).all()
    return sorted(t.split(": ", 1)[1].split()[0] for t in titles)


def _create(c: TestClient, seed: Seed, expect: int = 201, **kw: Any) -> dict[str, Any]:
    body = {
        "name": "Борг",
        "kind": "membership_debt",
        "days_before": DAYS_AFTER,
        "user_ids": [seed.admin.id],
        **kw,
    }
    r = c.post(RULES, json=body)
    assert r.status_code == expect, r.text
    return dict(r.json())


def _patch(c: TestClient, rule: dict[str, Any], expect: int = 200, **kw: Any) -> dict[str, Any]:
    r = c.patch(f"{RULES}/{rule['id']}", json=kw)
    assert r.status_code == expect, r.text
    return dict(r.json())


@pytest.fixture
def debts(admin_client: TestClient, seed: Seed) -> dict[int, str]:
    """People whose reminder day was 0, 1, 10, 31 and 32 days ago, named by that number."""
    for resource in ("athlete.core", "membership", "membership.payment"):
        set_level(admin_client, seed, resource, "read")
    home = club(admin_client, "Дім", [seed.coach.id])
    plan = _plan(admin_client)
    out = {}
    for late in LATE:
        a = athlete(admin_client, f"Борг{late}", home)
        start = TODAY - timedelta(days=DAYS_AFTER + late)
        out[late] = _m(admin_client, a, plan, start_date=start.isoformat())["id"]
    return out


def test_switched_off_and_on_again_the_next_day(
    admin_client: TestClient, db: Session, seed: Seed, debts: dict[int, str]
) -> None:
    rule = _create(admin_client, seed, enabled=False)
    assert _scan(db) == 0
    _patch(admin_client, rule, enabled=True)
    _scan(db)
    assert _told(db) == ["Борг0"]  # the missed ones stay untold


def test_a_new_rule_takes_only_new_debts(
    admin_client: TestClient, db: Session, seed: Seed, debts: dict[int, str]
) -> None:
    rule = _create(admin_client, seed)
    assert rule["effective_from"] == TODAY.isoformat()
    assert _scan(db) == 1 and _scan(db) == 0
    assert _told(db) == ["Борг0"]
    # Tomorrow and later the debts of before the start still are not candidates.
    assert _scan(db, TODAY + timedelta(days=1)) == 0


def test_the_missed_ones_only_after_the_count(
    admin_client: TestClient, db: Session, seed: Seed, debts: dict[int, str]
) -> None:
    asked = _create(admin_client, seed, 409, include_missed=True)
    # Nobody is named; the debt of today is not a missed one, the 32nd day is too old.
    assert asked == {"detail": "missed_debts", "people": 1, "reminders": 3}
    assert db.scalars(select(ReminderRule)).all() == []
    assert db.scalars(select(Delivery)).all() == []
    rule = _create(admin_client, seed, include_missed=True, confirm=True)
    assert rule["effective_from"] is None
    assert _scan(db) == 4 and _scan(db) == 0
    assert _told(db) == ["Борг0", "Борг1", "Борг10", "Борг31"]


def test_what_was_told_already_is_neither_counted_nor_repeated(
    admin_client: TestClient, db: Session, seed: Seed, debts: dict[int, str]
) -> None:
    rule = _create(admin_client, seed, include_missed=True, confirm=True)
    assert _scan(db) == 4
    _patch(admin_client, rule, enabled=False)
    # Nothing is left to tell, so nothing is asked.
    assert _patch(admin_client, rule, enabled=True, include_missed=True)["effective_from"] is None
    assert _scan(db) == 0


def test_the_count_is_what_would_be_sent(
    app: FastAPI,
    admin_client: TestClient,
    coach_client: TestClient,
    db: Session,
    seed: Seed,
    debts: dict[int, str],
) -> None:
    """Staff by what each may see, and the cabinets; another club's debts are not in it."""
    child = _athlete(admin_client, "Дитина", _born(10))
    _join(app, _invite(admin_client, child, "parent")["url"], "mum")
    plan = _plan(admin_client)
    start = TODAY - timedelta(days=DAYS_AFTER + 5)
    _m(admin_client, child, plan, start_date=start.isoformat())
    people = [seed.admin.id, seed.coach.id]
    want = {"user_ids": people, "to_cabinets": True, "include_missed": True}
    asked = _create(admin_client, seed, 409, **want)
    # The administrator hears of 1, 10, 31 and the child; the coach of his club's three;
    # the parent of the child.
    assert asked == {"detail": "missed_debts", "people": 3, "reminders": 8}
    _create(admin_client, seed, **want, confirm=True)
    assert _scan(db) == 8 + 2  # and the debt of today, to the administrator and the coach
    assert _scan(db) == 0


def test_other_changes_keep_the_day(
    admin_client: TestClient, db: Session, seed: Seed, debts: dict[int, str]
) -> None:
    rule = _create(admin_client, seed)
    day = TODAY - timedelta(days=5)
    stored = db.get(ReminderRule, rule["id"])
    assert stored is not None
    stored.effective_from = day
    db.commit()
    for change in ({"name": "Інша назва"}, {"send_time": "08:30"}, {"include_missed": True}):
        assert _patch(admin_client, rule, **change)["effective_from"] == day.isoformat()
    _scan(db)
    assert _told(db) == ["Борг0", "Борг1"]


def test_a_rule_of_the_version_before_goes_on_as_it_was(
    admin_client: TestClient, db: Session, seed: Seed, debts: dict[int, str]
) -> None:
    """Enabled at the upgrade: no day, and nothing changes; edited: still none."""
    rule = _create(admin_client, seed, include_missed=True, confirm=True)
    assert _patch(admin_client, rule, name="Інша назва")["effective_from"] is None
    assert _scan(db) == 4


def test_a_day_off_is_a_new_start(
    admin_client: TestClient, db: Session, seed: Seed, debts: dict[int, str]
) -> None:
    rule = _create(admin_client, seed, include_missed=True, confirm=True)
    _patch(admin_client, rule, enabled=False)
    assert _patch(admin_client, rule, enabled=True)["effective_from"] == TODAY.isoformat()
    # The same for a rule brought back from the deleted ones and for one of another kind.
    stored = db.get(ReminderRule, rule["id"])
    assert stored is not None
    stored.effective_from = None
    db.commit()
    assert admin_client.delete(f"{RULES}/{rule['id']}").status_code == 204
    back = admin_client.post(f"{RULES}/{rule['id']}/restore").json()
    assert back["effective_from"] == TODAY.isoformat()
    other = _create(admin_client, seed, kind="birthday", days_before=0)
    assert other["effective_from"] is None
    changed = _patch(admin_client, other, kind="membership_debt")
    assert changed["effective_from"] == TODAY.isoformat()


def test_entered_late_after_the_start(
    admin_client: TestClient, db: Session, seed: Seed, debts: dict[int, str]
) -> None:
    """The reminder day decides, not the day of the entry: on the start day or later it is
    told although it was entered late; before it, it counts as missed."""
    rule = _create(admin_client, seed)
    stored = db.get(ReminderRule, rule["id"])
    assert stored is not None
    stored.effective_from = TODAY - timedelta(days=5)
    db.commit()
    plan = _plan(admin_client, "Другий")
    for name, late in (("Після", 4), ("Рівно", 5), ("Раніше", 6)):
        a = athlete(admin_client, name, None)
        start = TODAY - timedelta(days=DAYS_AFTER + late)
        _m(admin_client, a, plan, start_date=start.isoformat())
    # The price of a paid one was corrected today.
    a = athlete(admin_client, "Виправлений", None)
    start = TODAY - timedelta(days=DAYS_AFTER + 2)
    m = _m(admin_client, a, plan, start_date=start.isoformat())
    assert _pay(admin_client, m["id"], "1200").status_code == 201
    assert admin_client.patch(f"{API}/{m['id']}", json={"price": "1500"}).status_code == 200
    _scan(db)
    assert _told(db) == ["Борг0", "Борг1", "Виправлений", "Після", "Рівно"]


@pytest.fixture
def statements(db: Session) -> Iterator[list[str]]:
    seen: list[str] = []

    def note(_c: Any, _cur: Any, sql: str, *_a: Any) -> None:
        seen.append(sql)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", note)
    yield seen
    event.remove(engine, "before_cursor_execute", note)


def test_the_form_asks_with_the_count(
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    debts: dict[int, str],
    statements: list[str],
) -> None:
    page = admin_client.get("/notifications/rules/new")
    assert "data-include-missed" in page.text
    form = {
        "csrf_token": page_csrf(admin_client, "/notifications/rules/new"),
        "name": "Борг",
        "kind": "membership_debt",
        "days_before": str(DAYS_AFTER),
        "send_time": "09:00",
        "enabled": "true",
        "user_ids": seed.admin.id,
        "include_missed": "true",
    }
    statements.clear()
    r = admin_client.post("/notifications/rules/new", data=form)
    assert r.status_code == 422, r.text
    assert "data-missed-question" in r.text
    assert "Нагадувань: щонайменше 3. Отримувачів: щонайменше 1." in r.text
    assert "Борг10" not in r.text  # no names
    writes = [s for s in statements if re.match(r"\s*insert into (notif|remind)", s, re.I)]
    assert writes == []
    assert re.search(r'name="include_missed" value="true" checked', r.text)
    token = re.search(r'name="confirm" value="([^"]+)"', r.text)
    assert token is not None
    # Another debt meanwhile: another count is asked about anew.
    a = athlete(admin_client, "Новий", None)
    start = TODAY - timedelta(days=DAYS_AFTER + 2)
    _m(admin_client, a, _plan(admin_client, "Ще"), start_date=start.isoformat())
    r = admin_client.post("/notifications/rules/new", data={**form, "confirm": token[1]})
    assert r.status_code == 422 and "щонайменше 4." in r.text
    token = re.search(r'name="confirm" value="([^"]+)"', r.text)
    assert token is not None
    r = admin_client.post(
        "/notifications/rules/new", data={**form, "confirm": token[1]}, follow_redirects=False
    )
    assert r.status_code == 303, r.text
    (rule,) = db.scalars(select(ReminderRule)).all()
    assert rule.effective_from is None
    # It works already: there is nothing to choose.
    url = f"/notifications/rules/{rule.id}"
    assert "data-include-missed" not in admin_client.get(url).text
    # Off and on by the form, without the mark: from today.
    form.pop("include_missed")
    off = {k: v for k, v in form.items() if k != "enabled"}
    assert admin_client.post(url, data=off, follow_redirects=False).status_code == 303
    assert "data-include-missed" in admin_client.get(url).text
    assert admin_client.post(url, data=form, follow_redirects=False).status_code == 303
    db.expire_all()
    assert rule.effective_from == TODAY
    shown = admin_client.get(url).text
    assert "data-effective-from" in shown and TODAY.strftime("%d.%m.%Y") in shown


def test_a_coach_counts_only_his_club(
    admin_client: TestClient,
    coach_client: TestClient,
    db: Session,
    seed: Seed,
    debts: dict[int, str],
) -> None:
    set_level(admin_client, seed, "notification", "write")
    a = athlete(admin_client, "Чужий", club(admin_client, "Інший"))
    start = TODAY - timedelta(days=DAYS_AFTER + 2)
    _m(admin_client, a, _plan(admin_client, "Ще"), start_date=start.isoformat())
    [mine] = [c["id"] for c in coach_client.get("/api/v1/member-clubs").json()]
    body = {
        "name": "Борг",
        "kind": "membership_debt",
        "days_before": DAYS_AFTER,
        "user_ids": [seed.coach.id],
        "member_club_id": mine,
        "include_missed": True,
    }
    r = coach_client.post(RULES, json=body)
    assert (r.status_code, r.json()) == (
        409,
        {"detail": "missed_debts", "people": 1, "reminders": 3},
    )
