"""Broadcasts: one delivery per person and channel, the schedule, the fallback, the
repeat, and what keeps a message from being sent twice."""

from __future__ import annotations

import smtplib
from collections import Counter
from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.db import get_db, utcnow
from app.core.models import AuditLog, User
from app.modules.athletes.models import Athlete
from app.modules.broadcast import engine
from app.modules.broadcast.models import Broadcast
from app.modules.notifications.guard import INTERRUPTED
from app.modules.notifications.models import Delivery
from tests.api.broadcast_helpers import (
    API,
    Post,
    account,
    at,
    confirm,
    deliveries,
    draft,
    job,
    later,
    person,
    preview,
    recipients,
    send,
    stored,
)
from tests.api.conftest_b import club, disable_module, set_level
from tests.api.test_club_today import _set_zone
from tests.conftest import Seed

REFUSED = (403, {"ok": False, "error_code": 403, "description": "Forbidden: bot was blocked"})


def _thirty(db: Session, seed: Seed) -> list[str]:
    """Ten people of each kind: a chat with the bot, a letter, an account. Every second
    one can be reached in two ways."""
    ids = []
    for n in range(10):
        ids.append(
            person(
                db, seed, f"Чат{n}", chat=f"70{n}", email=f"chat{n}@example.com" if n % 2 else None
            )
        )
        ids.append(person(db, seed, f"Лист{n}", email=f"mail{n}@example.com"))
        ids.append(person(db, seed, f"Кабінет{n}"))
        account(db, seed, f"cabinet{n}", ids[-1], chat=f"80{n}" if n % 2 else None)
    return ids


def test_thirty_people_one_delivery_per_person_and_channel(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    ids = _thirty(db, seed)
    b = draft(admin_client, ids)
    seen = preview(admin_client, b)
    assert seen["recipients"] == seen["reachable"] == 30 and seen["missing"] == []
    assert seen["by_channel"] == {"telegram": 15, "email": 10, "in_app": 5}
    assert deliveries(db) == []  # the check sends nothing

    confirm(admin_client, b)
    rows, queued = recipients(db, b), deliveries(db)
    assert len(rows) == len(queued) == 30
    assert {r.delivery_id for r in rows} == {d.id for d in queued}
    assert len({(r.id, r.channel) for r in rows}) == 30
    assert Counter(d.channel for d in queued) == {"telegram": 15, "email": 10, "in_app": 5}

    post = Post(db)
    for _ in range(4):  # several runs send each of them once
        post.run()
    assert len(deliveries(db)) == 30
    assert len(post.chats()) == len(set(post.chats())) == 15
    assert len(post.letters()) == len(set(post.letters())) == 10
    got = admin_client.get(f"{API}/{b}").json()
    assert got["status"] == "done" and got["counts"] == {"sent": 30}


def test_the_same_person_gets_one_message(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """Chosen twice (by hand, in "all"), and a parent of two children."""
    first = person(db, seed, "Перша", years=10, parents=(("Мама", "mama@example.com"),))
    second = person(db, seed, "Друга", years=12, parents=(("Мама", "Mama@example.com"),))
    b = send(
        admin_client, [], selection={"athletes": [first], "segments": ["all"]}, text="Для {ім'я}"
    )
    rows = recipients(db, b)
    assert len(rows) == 1 and set(rows[0].athlete_ids) == {first, second}
    assert rows[0].relation == "parent"


def test_a_scheduled_one_goes_by_the_clock_of_the_club(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Плановий", email="plan@example.com")
    due = later(5).replace(second=0, microsecond=0)
    # A club in another zone than the server.
    _set_zone(db, seed.club.id, seed.admin.id, "America/New_York")
    wall = due.astimezone(ZoneInfo("America/New_York")).strftime("%Y-%m-%dT%H:%M")
    b = draft(admin_client, [a], scheduled_at=wall)
    assert confirm(admin_client, b)["status"] == "scheduled"
    assert engine.aware(stored(db, b).scheduled_at) == due
    post = Post(db)
    post.run(due - timedelta(minutes=1))
    assert recipients(db, b) == [] and deliveries(db) == []
    job(db, due)
    assert stored(db, b).status == "sending" and len(deliveries(db)) == 1
    post.run(due + timedelta(minutes=1))
    assert post.letters() == ["plan@example.com"] and stored(db, b).status == "done"


def test_cancel_before_sending(admin_client: TestClient, db: Session, seed: Seed) -> None:
    a = person(db, seed, "Плановий", email="plan@example.com")
    due = later(5)
    b = send(admin_client, [a], scheduled_at=at(due))
    r = admin_client.post(f"{API}/{b}/cancel")
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    post = Post(db)
    job(db, due)
    post.run(due + timedelta(hours=1))
    assert deliveries(db) == [] and post.letters() == []
    assert admin_client.post(f"{API}/{b}/cancel").status_code == 409
    # It was never sent, so there is nothing to repeat.
    assert admin_client.post(f"{API}/{b}/retry", json={}).status_code == 409


def test_a_scheduled_one_can_be_changed(admin_client: TestClient, db: Session, seed: Seed) -> None:
    a = person(db, seed, "Плановий", email="plan@example.com")
    due = later(5)
    b = send(admin_client, [a], scheduled_at=at(due))
    r = admin_client.put(f"{API}/{b}", json={"title": "Інше", "text": "Інше", "selection": {}})
    assert r.status_code in (409, 422)
    assert admin_client.post(f"{API}/{b}/reopen").json()["status"] == "draft"
    job(db, due)
    assert deliveries(db) == []


def test_nobody_new_is_added_and_who_left_is_not_told(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    stays = person(db, seed, "Лишається", email="stays@example.com")
    leaves = person(db, seed, "Вибуває", email="leaves@example.com")
    due = later(5)
    b = send(admin_client, [], selection={"segments": ["all"]}, scheduled_at=at(due))
    person(db, seed, "Новий", email="new@example.com")
    db.execute(update(Athlete).where(Athlete.id == leaves).values(status="left"))
    db.commit()
    job(db, due)
    assert [r.athlete_ids for r in recipients(db, b)] == [[stays]]


def test_a_day_late_is_not_sent(admin_client: TestClient, db: Session, seed: Seed) -> None:
    a = person(db, seed, "Плановий", email="plan@example.com")
    due = later(5)
    b = send(admin_client, [a], scheduled_at=at(due))
    job(db, due + timedelta(hours=25))
    got = stored(db, b)
    assert (got.status, got.reason) == ("cancelled", "missed") and deliveries(db) == []
    assert "Сервер не працював" in admin_client.get(f"/broadcasts/{b}").text


def test_the_sender_lost_the_right_before_the_time(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Клуб тренера", [seed.coach.id])
    assert set_level(admin_client, seed, "athlete.core", "read") < 300
    assert set_level(admin_client, seed, "broadcast", "write") < 300
    a = person(db, seed, "Плановий", email="plan@example.com", member_club=home)
    due = later(5)
    b = send(coach_client, [a], scheduled_at=at(due))
    assert set_level(admin_client, seed, "broadcast", "read") < 300
    job(db, due)
    got = stored(db, b)
    assert (got.status, got.reason) == ("cancelled", "no_rights") and deliveries(db) == []


def test_the_sender_left_while_it_was_going_out(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Клуб тренера", [seed.coach.id])
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "broadcast", "write")
    a = person(db, seed, "Черговий", email="queue@example.com", member_club=home)
    b = send(coach_client, [a])
    db.execute(update(User).where(User.id == seed.coach.id).values(is_active=False))
    db.commit()
    post = Post(db)
    post.run()
    assert post.letters() == []
    assert [r.status for r in recipients(db, b)] == ["cancelled"]


# ---- the fallback and the repeat ----------------------------------------------------------


def test_a_refused_channel_falls_back_to_the_next(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Запасний", chat="900", email="spare@example.com")
    b = send(admin_client, [a])
    post = Post(db)
    post.bot.replies = [REFUSED]
    post.run()
    row = recipients(db, b)[0]
    assert (row.channel, row.status) == ("email", "pending")
    post.run()
    assert post.letters() == ["spare@example.com"]
    row = recipients(db, b)[0]
    assert row.status == "sent" and stored(db, b).status == "done"
    assert [(d.channel, d.status) for d in deliveries(db)] == [
        ("telegram", "failed"),
        ("email", "sent"),
    ]


def test_only_the_chosen_channels_are_used(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Запасний", chat="900", email="spare@example.com")
    b = send(admin_client, [a], channels=["telegram"])
    post = Post(db)
    post.bot.replies = [REFUSED]
    for _ in range(3):
        post.run()
    assert [r.status for r in recipients(db, b)] == ["failed"]
    assert post.letters() == [] and len(post.bot.sent()) == 1  # a final refusal is final
    got = admin_client.get(f"{API}/{b}").json()
    assert got["status"] == "done" and got["counts"] == {"failed": 1}


def test_a_server_that_does_not_answer_twice_falls_back(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Запасний", chat="900", email="spare@example.com")
    b = send(admin_client, [a])
    post = Post(db)
    post.bot.replies = [(502, {"ok": False})] * 2
    post.run()
    assert recipients(db, b)[0].channel == "telegram"  # it tries again first
    post.run(later(1))
    assert recipients(db, b)[0].channel == "email"
    post.run(later(8))
    assert len(post.bot.sent()) == 2 and post.letters() == ["spare@example.com"]


def test_retry_sends_only_to_those_who_did_not_get_it(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    ok = person(db, seed, "Отримав", email="ok@example.com")
    bad = person(db, seed, "Невдача", chat="901")
    none = person(db, seed, "Безканалу")
    b = send(admin_client, [ok, bad, none])
    post = Post(db)
    post.bot.replies = [REFUSED]
    post.run()
    counts = admin_client.get(f"{API}/{b}").json()["counts"]
    assert counts == {"sent": 1, "failed": 1, "no_channel": 1}

    # The one without a channel has an e-mail now.
    db.execute(update(Athlete).where(Athlete.id == none).values(email="found@example.com"))
    db.commit()
    assert admin_client.post(f"{API}/{b}/retry", json={}).json()["status"] == "sending"
    # A second press while it goes changes nothing.
    assert admin_client.post(f"{API}/{b}/retry", json={}).status_code == 409
    for _ in range(3):
        post.run()
    assert post.letters() == ["found@example.com", "ok@example.com"]
    assert post.chats() == ["901", "901"]
    assert admin_client.get(f"{API}/{b}").json()["counts"] == {"sent": 3}
    assert len(recipients(db, b)) == 3 and len(deliveries(db)) == 3


def test_a_retry_may_fall_back_again(admin_client: TestClient, db: Session, seed: Seed) -> None:
    a = person(db, seed, "Уперта", chat="902", email="stubborn@example.com")
    b = send(admin_client, [a])
    post = Post(db, mail_error=smtplib.SMTPResponseException(451, b"later"))
    post.bot.replies = [REFUSED, REFUSED]
    post.run()
    for hours in (0, 1, 3, 9, 24, 48):
        post.run(later(hours))
    assert [r.status for r in recipients(db, b)] == ["failed"]
    post.mail_error = None
    admin_client.post(f"{API}/{b}/retry", json={})
    post.run()  # the bot refuses again
    post.run()
    assert [(r.channel, r.status) for r in recipients(db, b)] == [("email", "sent")]
    assert len(deliveries(db)) == 2


def test_stop_while_it_is_going_out(admin_client: TestClient, db: Session, seed: Seed) -> None:
    ids = [person(db, seed, f"Особа{n}", email=f"p{n}@example.com") for n in range(3)]
    b = send(admin_client, ids)
    first = deliveries(db)[0]
    post = Post(db)
    post.dispatch(batch_size=1)
    assert admin_client.post(f"{API}/{b}/cancel").json()["status"] == "cancelled"
    for _ in range(3):
        post.run()
    assert post.letters() == [first.recipient]
    assert admin_client.get(f"{API}/{b}").json()["counts"] == {"sent": 1, "cancelled": 2}


# ---- never twice -------------------------------------------------------------------------


def test_a_second_confirmation_is_refused(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Одна", email="one@example.com")
    b = draft(admin_client, [a])
    fingerprint = preview(admin_client, b)["fingerprint"]
    first = admin_client.post(f"{API}/{b}/confirm", json={"fingerprint": fingerprint})
    second = admin_client.post(f"{API}/{b}/confirm", json={"fingerprint": fingerprint})
    assert (first.status_code, second.status_code) == (200, 409)
    assert len(deliveries(db)) == 1


def test_two_workers_release_it_once(admin_client: TestClient, db: Session, seed: Seed) -> None:
    """Both workers read the broadcast as "scheduled"; one of them starts it."""
    a = person(db, seed, "Одна", email="one@example.com")
    due = later(5)
    b = send(admin_client, [a], scheduled_at=at(due))
    other = get_db().session()
    try:
        stale = other.get(Broadcast, b)
        assert stale is not None and stale.status == "scheduled"
        other.commit()
        job(db, due)
        engine._start_scheduled(other, stale, due)
        other.commit()
        engine.run(other, due)
    finally:
        other.close()
    assert len(recipients(db, b)) == len(deliveries(db)) == 1


def test_a_stop_in_the_middle_of_the_release_leaves_nothing_half_done(
    admin_client: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [person(db, seed, f"Особа{n}", email=f"p{n}@example.com") for n in range(3)]
    due = later(5)
    b = send(admin_client, ids, scheduled_at=at(due))
    real, calls = engine._queue, []

    def dies(*args: object) -> object:
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("power cut")
        return real(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(engine, "_queue", dies)
    job(db, due)
    assert stored(db, b).status == "scheduled" and deliveries(db) == []
    monkeypatch.setattr(engine, "_queue", real)
    job(db, due)
    assert len(deliveries(db)) == 3


def test_a_message_cut_off_on_its_way_is_not_sent_again_by_itself(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Обірвана", chat="903", email="cut@example.com")
    b = send(admin_client, [a])
    # The server stopped after it began to send.
    db.execute(
        update(Delivery)
        .where(Delivery.id == recipients(db, b)[0].delivery_id)
        .values(status="sending", attempts=1, updated_at=utcnow() - timedelta(hours=2))
    )
    db.commit()
    post = Post(db)
    for hours in (0, 1, 30):
        post.run(later(hours))
    assert post.bot.sent() == [] and post.letters() == []
    assert deliveries(db)[0].last_error == INTERRUPTED
    assert [r.status for r in recipients(db, b)] == ["unconfirmed"]
    html = admin_client.get(f"/broadcasts/{b}").text
    assert "Не підтверджено" in html and 'name="unconfirmed"' in html

    # A plain repeat leaves it alone; on the sender's own word it goes once more.
    admin_client.post(f"{API}/{b}/retry", json={})
    post.run()
    assert post.bot.sent() == []
    admin_client.post(f"{API}/{b}/retry", json={"unconfirmed": True})
    post.run()
    assert post.chats() == ["903"] and [r.status for r in recipients(db, b)] == ["sent"]


def test_the_address_is_checked_right_before_sending(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The parent's e-mail was taken off the card after the confirmation."""
    a = person(db, seed, "Змінена", email="old@example.com")
    b = send(admin_client, [a])
    db.execute(update(Athlete).where(Athlete.id == a).values(email="new@example.com"))
    db.commit()
    post = Post(db)
    post.run()
    assert post.letters() == []
    admin_client.post(f"{API}/{b}/retry", json={})
    post.run()
    assert post.letters() == ["new@example.com"]


def test_the_module_switched_off_stops_the_job(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Плановий", email="plan@example.com")
    due = later(5)
    b = send(admin_client, [a], scheduled_at=at(due))
    disable_module(admin_client, "broadcast")
    job(db, due)
    assert stored(db, b).status == "scheduled" and deliveries(db) == []
    assert admin_client.get(API).status_code == 404
    assert admin_client.get("/broadcasts").status_code == 404


# ---- the change log ------------------------------------------------------------------------


def test_the_log_says_who_sent_to_whom_and_how_many(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Журнальна", email="log@example.com")
    none = person(db, seed, "Безканалу")
    b = send(admin_client, [a, none])
    entries = db.scalars(select(AuditLog).where(AuditLog.action == "broadcast_sent")).all()
    summary = [e for e in entries if e.entity_type == "broadcast"]
    each = [e for e in entries if e.entity_type == "athlete"]
    assert [e.entity_id for e in summary] == [b] and [e.entity_id for e in each] == [a]
    assert {e.actor_id for e in entries} == {seed.admin.id}
    changes = summary[0].changes or {}
    assert changes["recipients_count"][1] == 1 and changes["without_channel"][1] == 1
    assert "2" in changes["recipients"][1]
    # The text of a message is private, and no address is written down.
    everything = str(
        [e.changes for e in db.scalars(select(AuditLog)) if e.entity_type != "athlete"]
    )
    assert "Чекаємо" not in everything and "log@example.com" not in str(changes)
    page = admin_client.get("/admin/audit").text
    assert "Розсилку надіслано" in page and "Скільком надіслано" in page
    assert "broadcast.field" not in page and "audit.action." not in page


def test_the_log_of_a_scheduled_one_names_the_one_who_confirmed(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Журнальна", email="log@example.com")
    due = later(5)
    send(admin_client, [a], scheduled_at=at(due))
    job(db, due)
    e = db.scalar(
        select(AuditLog).where(
            AuditLog.action == "broadcast_sent", AuditLog.entity_type == "broadcast"
        )
    )
    assert e is not None and e.actor_id == seed.admin.id
