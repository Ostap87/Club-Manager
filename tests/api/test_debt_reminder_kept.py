"""A debt that is still owed is told: a waiting reminder is dropped only when nothing is
owed or another reminder surely tells it; the days of a working rule may be changed without
losing a new debt or telling one twice; a rule switched off for an hour loses nothing. And a
coach from whom the debtors are hidden hears of no debt. Nothing leaves the test."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import Role
from app.modules.notifications import delivery
from app.modules.notifications.models import Delivery, NotificationDestination, ReminderRule
from tests.api.conftest_b import athlete, club, disable_module, set_level
from tests.api.test_cabinet_reminders import TODAY, _now
from tests.api.test_debt_reminder_fresh import Wire, _debt_rule, _go, _rows
from tests.api.test_membership_money import API, _m, _pay, _plan
from tests.api.test_notifications import DESTS, RULES
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed, add_user

DEBTORS = "ui:membership.tab.debtors"


def _ago(days: int) -> str:
    return (TODAY - timedelta(days=days)).isoformat()


def _scan(db: Session, ahead: int = 0) -> int:
    db.expire_all()
    return delivery.daily_scan(db, "Europe/Kyiv", _now(day=TODAY + timedelta(days=ahead)))


def _create(c: TestClient, expect: int = 201, **kw: Any) -> dict[str, Any]:
    body = {"name": "Борг", "kind": "membership_debt", "days_before": 3, **kw}
    r = c.post(RULES, json=body)
    assert r.status_code == expect, r.text
    return dict(r.json())


def _patch(c: TestClient, rule: dict[str, Any], **kw: Any) -> dict[str, Any]:
    r = c.patch(f"{RULES}/{rule['id']}", json=kw)
    assert r.status_code == 200, r.text
    return dict(r.json())


@pytest.fixture
def home(admin_client: TestClient, seed: Seed) -> str:
    for resource in ("athlete.core", "membership", "membership.payment"):
        set_level(admin_client, seed, resource, "read")
    return club(admin_client, "Дім", [seed.coach.id])


@pytest.fixture
def owes(admin_client: TestClient, home: str) -> dict[str, str]:
    a = athlete(admin_client, "Боржник", home)
    plan = _plan(admin_client)
    m = _m(admin_client, a, plan, start_date=_ago(3))
    return {"a": a, "m": m["id"], "plan": plan, "home": home}


# ---- the membership of the notice is settled, something else is owed -------------------------


@pytest.mark.parametrize("why", ["too old", "before the first day"])
def test_an_older_debt_nobody_else_would_tell(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str], why: str
) -> None:
    ago = 60 if why == "too old" else 25
    old_plan = _plan(admin_client, "Старий", "900")
    _m(admin_client, owes["a"], old_plan, start_date=_ago(ago), end_date=_ago(ago - 10))
    rule = _debt_rule(db, seed)
    wire = Wire()
    if why == "before the first day":
        rule.effective_from = TODAY - timedelta(days=8)
        db.commit()
    assert _scan(db) == 1
    assert _pay(admin_client, owes["m"], "1200").status_code == 201
    assert _go(db, wire)["sent"] == 1
    (text,) = wire.texts()
    assert "Старий: залишок до сплати 900 ₴" in text and "Місячний" not in text
    assert [_scan(db, i) for i in range(3)] == [0, 0, 0]


def _oldest_and_next(c: TestClient, owes: dict[str, str]) -> str:
    """Besides the current one: a membership too old for the scan and the next one."""
    old = _plan(c, "Старий", "900")
    _m(c, owes["a"], old, start_date=_ago(60), end_date=_ago(31))
    return str(_m(c, owes["a"], owes["plan"], start_date=_ago(-28))["id"])


def test_a_next_membership_does_not_hide_the_oldest_debt(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    _debt_rule(db, seed)
    assert _scan(db) == 1
    ahead = _oldest_and_next(admin_client, owes)
    assert _pay(admin_client, owes["m"], "1200").status_code == 201
    wire = Wire()
    assert _go(db, wire)["sent"] == 1
    assert "Старий: залишок до сплати 2 100 ₴" in wire.texts()[0].replace("\xa0", " ")
    assert _pay(admin_client, ahead, "1200").status_code == 201
    assert [_scan(db, i) for i in (0, 31, 40)] == [0, 0, 0]


def test_a_corrected_first_day_does_not_hide_the_oldest_debt(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    _debt_rule(db, seed)
    assert _scan(db) == 1
    _m(admin_client, owes["a"], _plan(admin_client, "Старий", "900"), start_date=_ago(60))
    r = admin_client.patch(f"{API}/{owes['m']}", json={"start_date": _ago(1)})
    assert r.status_code == 200, r.text
    wire = Wire()
    assert _go(db, wire)["sent"] == 1 and "Старий" in wire.texts()[0]
    assert [_scan(db, i) for i in range(4)] == [0, 0, 1, 0]


def test_two_waiting_reminders_do_not_become_the_same_message(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    """Both of their memberships are paid; the oldest debt is told once, a payment taken
    back is told again, and trying the cancelled one by hand sends nothing twice."""
    _m(admin_client, owes["a"], _plan(admin_client, "Старий", "900"), start_date=_ago(60))
    month = {"start_date": _ago(25), "end_date": _ago(4)}
    second = _m(admin_client, owes["a"], owes["plan"], **month)["id"]
    _debt_rule(db, seed)
    assert _scan(db, -5) == 1 and _scan(db) == 1
    payment = _pay(admin_client, owes["m"], "1200").json()["id"]
    assert _pay(admin_client, second, "1200").status_code == 201
    wire = Wire()
    stats = _go(db, wire)
    assert (stats["sent"], stats["cancelled"]) == (1, 1)
    row = next(d for d in _rows(db) if d.status == "cancelled")
    assert row.last_error == "The debt has a reminder of its own"
    delivery.retry_now(row, _now())
    db.commit()
    assert _go(db, wire)["cancelled"] == 1 and len(wire.sent) == 1
    assert _scan(db) == 0
    assert admin_client.delete(f"{API}/payments/{payment}").status_code in (200, 204)
    assert _scan(db) == 1 and _scan(db) == 0


def test_a_debt_told_already_is_not_told_in_place_of_a_paid_one(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    old = _plan(admin_client, "Старий", "900")
    _m(admin_client, owes["a"], old, start_date=_ago(25), end_date=_ago(4))
    _debt_rule(db, seed)
    assert _scan(db, -5) == 1
    wire = Wire()
    assert _go(db, wire)["sent"] == 1
    assert _scan(db) == 1
    assert _pay(admin_client, owes["m"], "1200").status_code == 201
    assert _go(db, wire)["cancelled"] == 1 and len(wire.sent) == 1


def test_the_reason_names_the_other_reminder(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    """The earlier debt is due by itself; so is a membership whose day is still ahead."""
    _m(admin_client, owes["a"], owes["plan"], start_date=_ago(25), end_date=_ago(4))
    _debt_rule(db, seed)
    assert _scan(db) == 1
    assert _pay(admin_client, owes["m"], "1200").status_code == 201
    wire = Wire()
    assert _go(db, wire)["cancelled"] == 1
    assert _rows(db)[0].last_error == "The debt has a reminder of its own"
    assert _scan(db) == 1 and _go(db, wire)["sent"] == 1


def test_a_next_membership_waits_for_its_own_day(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    _debt_rule(db, seed)
    assert _scan(db) == 1
    _m(admin_client, owes["a"], owes["plan"], start_date=_ago(-30))
    assert _pay(admin_client, owes["m"], "1200").status_code == 201
    wire = Wire()
    assert _go(db, wire)["cancelled"] == 1 and wire.sent == []
    assert _scan(db, 32) == 0 and _scan(db, 33) == 1


def test_a_module_off_is_not_called_paid(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    _debt_rule(db, seed)
    _scan(db)
    disable_module(admin_client, "membership")
    _go(db, Wire())
    assert _rows(db)[0].last_error == "No longer relevant"


# ---- the reminder day is moved ---------------------------------------------------------------


@pytest.mark.parametrize(("before", "after"), [(10, 3), (3, 10), (10, 0)])
def test_the_days_of_a_working_rule_are_changed(
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    home: str,
    before: int,
    after: int,
) -> None:
    """What was new stays new, what was missed stays missed, whatever the days."""
    plan = _plan(admin_client)
    for name, ago in (("Новий", before - 5), ("Рівно", before), ("Пропущений", before + 1)):
        a = athlete(admin_client, name, home)
        _m(admin_client, a, plan, start_date=_ago(ago))
    rule = _create(admin_client, days_before=before, user_ids=[seed.admin.id])
    _patch(admin_client, rule, days_before=after)
    for ahead in range(16):
        _scan(db, ahead)
    titles = sorted(d.title.split(": ")[1].split()[0] for d in _rows(db))
    assert titles == ["Новий", "Рівно"]


@pytest.mark.parametrize("after", [0, 5])
@pytest.mark.parametrize("sent", [True, False])
def test_told_once_although_the_days_were_changed(
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    owes: dict[str, str],
    after: int,
    sent: bool,
) -> None:
    """Sent before the change or waiting through it: one message each, staff and cabinet.
    One that waited goes on the new day when that is still ahead."""
    child = _athlete(admin_client, "Дитина", _born(10))
    _join(app, _invite(admin_client, child, "parent")["url"], "mum")
    _m(admin_client, child, owes["plan"], start_date=_ago(3))
    rule = _create(admin_client, user_ids=[seed.admin.id], to_cabinets=True)
    assert _scan(db) == 3
    wire = Wire()
    if sent:
        assert _go(db, wire)["sent"] == 3
    _patch(admin_client, rule, days_before=after)
    total = 3 if sent else 0
    for ahead in range(5):
        assert _scan(db, ahead) == (3 if (sent, after, ahead) == (False, 5, 2) else 0)
        total += _go(db, wire, _now("10:30", TODAY + timedelta(days=ahead)))["sent"]
    assert total == 3
    # The preview knows them too.
    _patch(admin_client, rule, enabled=False)
    _patch(admin_client, rule, enabled=True, include_missed=True)


@pytest.mark.parametrize("ago", [1, 20])
def test_the_first_day_is_corrected_while_it_waits(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str], ago: int
) -> None:
    """The new day is ahead: it has its reminder then. It is before the first day of the
    rule: the scan would never take it, so the waiting one goes."""
    _create(admin_client, user_ids=[seed.admin.id])
    assert _scan(db) == 1
    r = admin_client.patch(f"{API}/{owes['m']}", json={"start_date": _ago(ago)})
    assert r.status_code == 200, r.text
    stats = _go(db, Wire())
    later = [_scan(db, i) for i in range(4)]
    if ago == 1:
        assert (stats["sent"], stats["cancelled"], later) == (0, 1, [0, 0, 1, 0])
    else:
        assert (stats["sent"], stats["cancelled"], later) == (1, 0, [0, 0, 0, 0])


# ---- the rule is off for a while; a coach comes back -----------------------------------------


def test_off_and_on_the_same_day_loses_nothing(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    rule = _create(admin_client, user_ids=[seed.admin.id])
    assert _scan(db) == 1
    for off, on in (
        (lambda: _patch(admin_client, rule, enabled=False), {"enabled": True}),
        (lambda: admin_client.delete(f"{RULES}/{rule['id']}"), None),
    ):
        off()
        assert _go(db, Wire())["cancelled"] == 1
        assert _scan(db) == 0
        if on is None:
            assert admin_client.post(f"{RULES}/{rule['id']}/restore").status_code == 200
        else:
            _patch(admin_client, rule, **on)
        assert _scan(db) == 1 and _scan(db) == 0
    assert _go(db, Wire())["sent"] == 1 and _scan(db) == 0


def test_a_coach_who_works_with_the_athlete_again(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    _create(admin_client, user_ids=[seed.coach.id])
    assert _scan(db) == 1
    away = club(admin_client, "Чужий")
    url = f"/api/v1/athletes/{owes['a']}"
    assert admin_client.patch(url, json={"member_club": away}).status_code == 200
    assert _go(db, Wire())["cancelled"] == 1 and _scan(db) == 0
    assert admin_client.patch(url, json={"member_club": owes["home"]}).status_code == 200
    assert _scan(db) == 1 and _go(db, Wire())["sent"] == 1


def test_a_text_made_today_is_not_called_late(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    _debt_rule(db, seed)
    _scan(db)
    wire = Wire()
    assert _go(db, wire, _now(day=TODAY + timedelta(days=3)))["sent"] == 1
    assert "Це повідомлення від" not in wire.texts()[0]


# ---- the count ------------------------------------------------------------------------------


def test_the_count_tells_nothing_of_a_person_the_form_does_not_show(
    admin_client: TestClient, db: Session, seed: Seed, home: str
) -> None:
    """The super-administrator is seen by nobody else: a rule that has him keeps him, and
    the number says "at least"."""
    a = athlete(admin_client, "Боржник", home)
    _m(admin_client, a, _plan(admin_client), start_date=_ago(8))
    seed.admin.is_superadmin = False
    db.commit()
    owner = add_user(db, seed.club, "owner1", "Owner1-pass-123", Role.ADMIN, superadmin=True)
    rule = ReminderRule(
        club_id=seed.club.id,
        name="Борг",
        kind="membership_debt",
        days_before=3,
        send_time="09:00",
        enabled=False,
        destination_ids=[],
        user_ids=[seed.admin.id, owner.id],
        emails=[],
        to_cabinets=False,
    )
    db.add(rule)
    db.commit()
    body = {"enabled": True, "include_missed": True, "user_ids": [seed.admin.id]}
    r = admin_client.patch(f"{RULES}/{rule.id}", json=body)
    assert (r.status_code, r.json()) == (
        409,
        {"detail": "missed_debts", "people": 1, "reminders": 1},
    )
    assert _patch(admin_client, {"id": rule.id}, **body, confirm=True)["enabled"]
    assert _scan(db) == 2


# ---- a coach from whom the debtors are hidden -------------------------------------------------


def test_hidden_debtors_are_not_told_by_reminders(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    _create(admin_client, user_ids=[seed.admin.id, seed.coach.id])
    assert _scan(db) == 2
    ui_set(admin_client, DEBTORS, False)
    stats = _go(db, Wire())  # the coach's waits already
    assert (stats["sent"], stats["cancelled"]) == (1, 1)
    status = {d.recipient_user_id: d.status for d in _rows(db)}
    assert status == {seed.admin.id: "sent", seed.coach.id: "cancelled"}
    assert _scan(db) == 0
    ui_set(admin_client, DEBTORS, True, seed.coach.id)  # to this one they are shown
    assert _scan(db) == 1


def test_a_rule_of_a_coach_from_whom_the_debtors_are_hidden(
    admin_client: TestClient,
    coach_client: TestClient,
    db: Session,
    seed: Seed,
    owes: dict[str, str],
) -> None:
    """It stays and is silent, also for the group he chose; the page says why; saved by an
    administrator, it works again."""
    set_level(admin_client, seed, "notification", "write")
    dest = {
        "name": "Група",
        "kind": "telegram",
        "address": "-100200",
        "member_club_id": owes["home"],
    }
    group = admin_client.post(DESTS, json=dest).json()["id"]
    body = {
        "member_club_id": owes["home"],
        "user_ids": [seed.coach.id],
        "destination_ids": [group],
    }
    rule = _create(coach_client, **body)
    assert "data-rule-silent" not in coach_client.get("/notifications/rules").text
    assert _scan(db) == 2
    ui_set(admin_client, DEBTORS, False)
    wire = Wire()
    assert _go(db, wire)["cancelled"] == 2 and wire.sent == []
    assert _scan(db) == 0
    for client in (coach_client, admin_client):
        assert client.get("/notifications/rules").text.count("data-rule-silent") == 1
    # The form does not say how many cabinets hear of a debt today.
    clubs = ReminderRule(
        club_id=seed.club.id,
        name="Борг клубу",
        kind="membership_debt",
        days_before=3,
        send_time="09:00",
        enabled=True,
        member_club_id=owes["home"],
        destination_ids=[],
        user_ids=[seed.admin.id],
        emails=[],
        to_cabinets=True,
        created_by=seed.admin.id,
        updated_by=seed.admin.id,
    )
    db.add(clubs)
    db.commit()
    for rule_id in (rule["id"], clubs.id):
        assert "data-reach" not in coach_client.get(f"/notifications/rules/{rule_id}").text
    assert "data-reach" in admin_client.get(f"/notifications/rules/{clubs.id}").text
    clubs.enabled = False
    db.commit()
    # No new one, and no count of what is hidden.
    missed = _create(coach_client, 422, **body, include_missed=True)
    assert missed["errors"] == {"kind": "notifications.error.kind_forbidden"}
    new = coach_client.get("/notifications/rules/new").text
    assert 'value="membership_debt"' not in new and 'value="membership_expiring"' in new
    # His own rule is not turned into another kind by opening and saving it.
    form = coach_client.get(f"/notifications/rules/{rule['id']}").text
    assert re.search(r'value="membership_debt" selected', form)
    _patch(admin_client, rule, name="Борг клубу")
    assert "data-rule-silent" not in admin_client.get("/notifications/rules").text
    assert _scan(db) == 1  # the group; the coach himself still hears nothing
    assert db.scalars(select(NotificationDestination.id)).all() == [group]
    waiting = db.scalars(select(Delivery).where(Delivery.status == "queued")).all()
    assert [d.recipient for d in waiting] == ["-100200"]
