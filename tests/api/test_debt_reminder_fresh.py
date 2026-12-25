"""A reminder of a debt that waited in the queue says what is owed when it goes out: the
debt is worked out again right before sending, on every channel and for every kind of
recipient. Paid, deleted or moved to another day: it is cancelled, and a debt that comes
back is told. The clock is the ``now`` given to the scan and the dispatch; nothing leaves
the test."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.models import Role
from app.modules.athletes.models import Athlete
from app.modules.notifications import delivery
from app.modules.notifications.channels import DeliveryResult, InAppChannel, OutgoingMessage
from app.modules.notifications.models import (
    Delivery,
    Notification,
    NotificationDestination,
    NotificationPref,
    ReminderRule,
)
from tests.api.conftest_b import athlete, club, disable_module, set_level
from tests.api.test_cabinet_reminders import (
    TODAY,
    _choose,
    _link_telegram,
    _now,
    _rule,
    _scan,
    _set_email,
    _user,
)
from tests.api.test_membership_money import API, _m, _pay, _plan
from tests.api.test_notifications import _live
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.conftest import Seed, add_user

START = TODAY - timedelta(days=10)
GONE = "Nothing is owed any more"


class Wire:
    """Telegram and mail in one: keeps what was sent, fails while ``down``."""

    name = "wire"

    def __init__(self) -> None:
        self.sent: list[OutgoingMessage] = []
        self.down = False
        self.before: Callable[[OutgoingMessage], None] | None = None

    def send(self, message: OutgoingMessage) -> DeliveryResult:
        if self.before is not None:
            self.before(message)
        if self.down:
            return DeliveryResult.failed("no answer")
        self.sent.append(message)
        return DeliveryResult.success()

    def texts(self) -> list[str]:
        return [f"{m.title}\n{m.body}".replace("\xa0", " ") for m in self.sent]


def _go(db: Session, wire: Wire, now: datetime | None = None) -> dict[str, int]:
    channels: dict[str, Any] = {"telegram": wire, "email": wire, "in_app": InAppChannel(db)}
    return delivery.dispatch(
        db, _live(), "prod", channels=channels, now=now or _now("10:00"), timezone="Europe/Kyiv"
    )


def _rows(db: Session) -> list[Delivery]:
    db.expire_all()
    return list(db.scalars(select(Delivery).order_by(Delivery.created_at, Delivery.id)))


def _debt_rule(db: Session, seed: Seed, **kw: Any) -> ReminderRule:
    """To one general group unless something else is asked for."""
    group = NotificationDestination(
        club_id=seed.club.id, name="Група", kind="telegram", address="-100200", is_active=True
    )
    db.add(group)
    db.commit()
    values = {"destination_ids": [group.id], "to_cabinets": False, "days_before": 3, **kw}
    return _rule(db, seed, kind="membership_debt", **values)


@pytest.fixture
def owes(admin_client: TestClient, seed: Seed) -> dict[str, str]:
    """Somebody who owes 1200 since ten days ago."""
    for resource in ("athlete.core", "membership", "membership.payment"):
        set_level(admin_client, seed, resource, "read")
    home = club(admin_client, "Дім", [seed.coach.id])
    a = athlete(admin_client, "Боржник", home)
    plan = _plan(admin_client)
    m = _m(admin_client, a, plan, start_date=START.isoformat())
    return {"a": a, "m": m["id"], "plan": plan, "home": home}


def test_nothing_changed_the_same_text(db: Session, seed: Seed, owes: dict[str, str]) -> None:
    _debt_rule(db, seed)
    assert _scan(db) == 1
    (d,) = _rows(db)
    queued = (d.title, d.body, d.dedup_key)
    wire = Wire()
    assert _go(db, wire)["sent"] == 1
    (d,) = _rows(db)
    assert (d.title, d.body, d.dedup_key) == queued
    assert "1 200 ₴" in wire.texts()[0] and "Боржник" in wire.texts()[0]
    assert _scan(db) == 0


def test_paid_while_it_waited_is_not_reminded(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    _debt_rule(db, seed, emails=["office@example.com"], user_ids=[seed.admin.id, seed.coach.id])
    assert _scan(db) == 4  # the group, the address, the administrator, the coach
    assert _pay(admin_client, owes["m"], "1200").status_code == 201
    wire = Wire()
    stats = _go(db, wire)
    assert wire.sent == [] and db.scalars(select(Notification)).all() == []
    assert (stats["sent"], stats["cancelled"]) == (0, 4)
    assert {(d.status, d.last_error) for d in _rows(db)} == {("cancelled", GONE)}
    # Not queued again and again.
    assert _scan(db) == 0 and len(_rows(db)) == 4


def test_a_part_paid_names_what_is_left(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    _debt_rule(db, seed, emails=["office@example.com"], user_ids=[seed.admin.id, seed.coach.id])
    assert _scan(db) == 4
    assert _pay(admin_client, owes["m"], "500").status_code == 201
    wire = Wire()
    assert _go(db, wire)["sent"] == 4
    shown = [n.body for n in db.scalars(select(Notification))]
    told = wire.texts() + [s.replace("\xa0", " ") for s in shown]
    assert len(told) == 4
    assert all("700 ₴" in t and "1 200" not in t for t in told), told
    # The log says what was sent.
    assert all("700" in d.body for d in _rows(db))
    assert _scan(db) == 0


def test_the_sum_covers_every_currency(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    euro = _plan(admin_client, "Збір", "80", currency="EUR")
    other = _m(
        admin_client,
        owes["a"],
        euro,
        start_date=(TODAY - timedelta(days=90)).isoformat(),
        end_date=(TODAY - timedelta(days=60)).isoformat(),
    )
    _debt_rule(db, seed)
    assert _scan(db) == 1
    assert "80 €" in _rows(db)[0].body and "1 200 ₴" in _rows(db)[0].body.replace("\xa0", " ")
    assert _pay(admin_client, other["id"], "30").status_code == 201
    assert _pay(admin_client, owes["m"], "200").status_code == 201
    wire = Wire()
    assert _go(db, wire)["sent"] == 1
    assert "50 € + 1 000 ₴" in wire.texts()[0]


def test_only_the_membership_it_is_about_is_paid(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    """An earlier debt that has its own day is told by its own reminder, not by this one."""
    earlier = _m(
        admin_client,
        owes["a"],
        owes["plan"],
        start_date=(TODAY - timedelta(days=30)).isoformat(),
        end_date=(TODAY - timedelta(days=11)).isoformat(),
    )
    _debt_rule(db, seed)
    assert _scan(db) == 1
    assert _pay(admin_client, owes["m"], "1200").status_code == 201
    wire = Wire()
    assert _go(db, wire)["cancelled"] == 1 and wire.sent == []
    assert _scan(db) == 1  # the earlier one, due within the month and never told
    assert _go(db, wire)["sent"] == 1
    assert "1 200 ₴" in wire.texts()[0]
    assert _scan(db) == 0
    assert _pay(admin_client, earlier["id"], "1200").status_code == 201


def test_a_deleted_membership_is_not_reminded(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    _debt_rule(db, seed)
    _scan(db)
    assert admin_client.delete(f"{API}/{owes['m']}").status_code == 204
    wire = Wire()
    assert _go(db, wire)["cancelled"] == 1 and wire.sent == []
    assert [d.last_error for d in _rows(db)] == [GONE]


def test_a_payment_taken_back_is_a_debt_again(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    _debt_rule(db, seed)
    _scan(db)
    payment = _pay(admin_client, owes["m"], "1200").json()
    wire = Wire()
    assert _go(db, wire)["cancelled"] == 1
    r = admin_client.delete(f"{API}/payments/{payment['id']}")
    assert r.status_code == 204, r.text
    assert _scan(db) == 1  # the cancelled one does not hide it
    assert _go(db, wire)["sent"] == 1 and "1 200 ₴" in wire.texts()[0]
    assert _scan(db) == 0  # told once
    # What was cancelled stays cancelled when somebody presses "Retry" in the log.
    old = next(d for d in _rows(db) if d.status == "cancelled")
    delivery.retry_now(old, _now("09:59"))
    db.commit()
    assert _go(db, wire)["cancelled"] == 1 and len(wire.sent) == 1


def test_paid_between_a_failure_and_the_next_attempt(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    _debt_rule(db, seed)
    _scan(db)
    wire = Wire()
    wire.down = True
    assert _go(db, wire)["failed"] == 1
    assert _pay(admin_client, owes["m"], "300").status_code == 201
    assert _go(db, wire, _now("10:05"))["failed"] == 1
    assert "900" in _rows(db)[0].body
    wire.down = False
    assert _pay(admin_client, owes["m"], "900").status_code == 201
    stats = _go(db, wire, _now("10:30"))
    assert stats["cancelled"] == 1 and wire.sent == []


def test_a_payment_that_comes_while_the_queue_is_sent(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    """Each message is checked by itself, not once for the whole run; and nothing is
    locked while a message is on its way: the payment is recorded meanwhile."""
    _debt_rule(db, seed, emails=["office@example.com"])
    assert _scan(db) == 2
    wire = Wire()

    def pay(_message: OutgoingMessage) -> None:
        wire.before = None
        assert _pay(admin_client, owes["m"], "1200").status_code == 201

    wire.before = pay
    stats = _go(db, wire)
    assert (stats["sent"], stats["cancelled"]) == (1, 1)


def test_the_first_day_was_corrected(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    """The reminder of the wrong day is dropped, and the right day has its own."""
    _debt_rule(db, seed)
    _scan(db)
    body = {"start_date": (TODAY - timedelta(days=1)).isoformat()}
    r = admin_client.patch(f"{API}/{owes['m']}", json=body)
    assert r.status_code == 200, r.text
    wire = Wire()
    assert _go(db, wire)["cancelled"] == 1 and wire.sent == []
    assert _scan(db) == 0  # its day has not come
    later = _now(day=TODAY + timedelta(days=2))
    assert delivery.daily_scan(db, "Europe/Kyiv", later) == 1


def test_a_coach_the_athlete_has_left_hears_no_sum(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    _debt_rule(db, seed, destination_ids=[], user_ids=[seed.admin.id, seed.coach.id])
    assert _scan(db) == 2
    away = club(admin_client, "Чужий")
    db.execute(update(Athlete).where(Athlete.id == owes["a"]).values(member_club_id=away))
    db.commit()
    stats = _go(db, Wire())
    assert (stats["sent"], stats["cancelled"]) == (1, 1)
    by_user = {d.recipient_user_id: (d.status, d.last_error) for d in _rows(db)}
    assert by_user[seed.coach.id] == ("cancelled", "Access revoked")
    assert by_user[seed.admin.id] == ("sent", None)


def test_a_new_administrator_is_told_and_the_former_one_is_not(
    db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    other = add_user(db, seed.club, "admin2", "Admin2-pass-123", Role.ADMIN)
    db.commit()
    rule = _debt_rule(db, seed, destination_ids=[], user_ids=[other.id])
    assert _scan(db) == 1
    other.is_active = False
    rule.user_ids = [seed.admin.id]
    db.commit()
    assert _scan(db) == 1
    stats = _go(db, Wire())
    assert (stats["sent"], stats["cancelled"]) == (1, 1)
    assert [n.user_id for n in db.scalars(select(Notification))] == [seed.admin.id]


def test_the_module_was_switched_off(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    _debt_rule(db, seed)
    _scan(db)
    disable_module(admin_client, "membership")
    wire = Wire()
    assert _go(db, wire)["cancelled"] == 1 and wire.sent == []


def test_parents_and_grown_athletes(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The cabinets, on the three channels, through the quiet hours."""
    child = _athlete(admin_client, "Дитина", _born(10))
    grown = _athlete(admin_client, "Дорослий", _born(25))
    mum = _join(app, _invite(admin_client, child, "parent")["url"], "mum")
    me = _join(app, _invite(admin_client, grown, "self")["url"], "me")
    for client, name, chat in ((mum, "mum", 7101), (me, "me", 7102)):
        _set_email(db, _user(db, name), f"{name}@example.com")
        _link_telegram(db, client, chat)
        _choose(client, "in_app", "telegram", "email")
    plan = _plan(admin_client)
    ms = {a: _m(admin_client, a, plan, start_date=START.isoformat())["id"] for a in (child, grown)}
    _debt_rule(db, seed, destination_ids=[], to_cabinets=True)
    assert _scan(db) == 6
    wire = Wire()
    night = _go(db, wire, _now("23:30"))  # in the application at once, the others wait
    assert (night["sent"], night["deferred"]) == (2, 4) and wire.sent == []
    assert _pay(admin_client, ms[child], "1200").status_code == 201
    assert _pay(admin_client, ms[grown], "450").status_code == 201
    morning = _go(db, wire, _now("09:00", TODAY + timedelta(days=1)))
    assert (morning["sent"], morning["cancelled"]) == (2, 2)
    assert sorted(m.to for m in wire.sent) == ["7102", "me@example.com"]
    assert all("залишок до сплати 750 ₴" in t for t in wire.texts()), wire.texts()


def test_a_reminder_queued_by_the_version_before(
    admin_client: TestClient, db: Session, seed: Seed, owes: dict[str, str]
) -> None:
    """What waits at the upgrade has the key and the link it always had: found by them."""
    rule = _debt_rule(db, seed)
    occasion = START + timedelta(days=3)
    key = delivery.dedup_key(
        rule.id, "membership_debt", owes["m"], occasion, "telegram", "-100200"
    )
    db.add(
        Delivery(
            club_id=seed.club.id,
            rule_id=rule.id,
            kind="membership_debt",
            channel="telegram",
            recipient="-100200",
            title="Старий текст",
            body="1200",
            link=f"/athletes/{owes['a']}",
            dedup_key=key,
        )
    )
    db.commit()
    assert _scan(db) == 0
    assert _pay(admin_client, owes["m"], "1100").status_code == 201
    wire = Wire()
    assert _go(db, wire)["sent"] == 1
    assert "залишок до сплати 100 ₴" in wire.texts()[0]
    assert db.scalars(select(NotificationPref)).all() == []
