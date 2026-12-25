"""The program was off for days: a message that says nothing any more is not sent, one that
still matters is, and it says of which day it is."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.modules.broadcast import engine
from app.modules.competitions.models import Tournament
from app.modules.equipment.models import EquipmentIssue
from app.modules.notifications import delivery
from app.modules.notifications.models import Delivery
from app.modules.notifications.rules import due_items
from app.modules.telegram_hub.models import TgPost
from tests.api.broadcast_helpers import Post, deliveries, person, recipients, send, stored
from tests.api.test_cabinet_reminders import _choose, _family, _mine, _now, _rule, _settings
from tests.api.test_groups import TODAY
from tests.api.test_notifications import _deliveries
from tests.api.test_session_changes import _address, _cancel, _path, _team, _told
from tests.api.test_telegram_hub import FakeTelegram, make_chat, run, tg  # noqa: F401
from tests.conftest import Seed

MAIL = {"emails": ["club@example.com"], "to_cabinets": False}


def _dispatch(db: Session, day: date, at: str = "10:05") -> dict[str, int]:
    stats = delivery.dispatch(db, _settings(), "dev", timezone="Europe/Kyiv", now=_now(at, day))
    db.expire_all()
    return dict(stats)


def _written(db: Session, moment: datetime) -> None:
    """The messages were queued then."""
    db.execute(update(Delivery).values(created_at=moment, updated_at=moment))
    db.commit()


def _scan(db: Session) -> None:
    delivery.daily_scan(db, "Europe/Kyiv", _now(), settings=_settings())
    _written(db, _now())


def _tournament(db: Session, seed: Seed, starts: date) -> Tournament:
    t = Tournament(club_id=seed.club.id, name="Кубок", starts_on=starts)
    db.add(t)
    db.commit()
    return t


def test_a_reminder_of_a_tournament_ends_with_its_day(db: Session, seed: Seed) -> None:
    starts = TODAY + timedelta(days=2)
    _tournament(db, seed, starts)
    _rule(db, seed, kind="tournament_upcoming", days_before=2, **MAIL)
    _scan(db)
    (d,) = _deliveries(db, kind="tournament_upcoming")
    assert d.last_day == starts
    assert _dispatch(db, starts + timedelta(days=1)) == {"sent": 0, "failed": 0, "cancelled": 1}
    assert (d.status, d.last_error) == ("cancelled", delivery.OUT_OF_DATE)


def test_on_the_day_itself_it_still_goes(db: Session, seed: Seed) -> None:
    starts = TODAY + timedelta(days=2)
    _tournament(db, seed, starts)
    _rule(db, seed, kind="tournament_upcoming", days_before=2, **MAIL)
    _scan(db)
    assert _dispatch(db, starts, "23:30")["sent"] == 1


def test_a_custom_reminder_ends_with_its_day(db: Session, seed: Seed) -> None:
    day = TODAY + timedelta(days=1)
    _rule(db, seed, kind="custom", days_before=1, custom_text="Збори", custom_date=day, **MAIL)
    _scan(db)
    assert _dispatch(db, day + timedelta(days=1))["cancelled"] == 1


def test_which_kinds_have_a_last_day(admin_client: TestClient, db: Session, seed: Seed) -> None:
    """What is owed or has ended matters whenever it comes."""
    from app.modules.athletes.models import Athlete
    from app.modules.equipment.models import EquipmentItem

    a = Athlete(
        club_id=seed.club.id,
        last_name="Іменинник",
        first_name="Тест",
        birth_date=date(1996, TODAY.month, min(TODAY.day, 28)),
    )
    db.add(a)
    db.commit()
    for due in (TODAY, TODAY - timedelta(days=1)):
        item = EquipmentItem(club_id=seed.club.id, name="Рукавиці")
        db.add(item)
        db.commit()
        db.add(
            EquipmentIssue(
                club_id=seed.club.id,
                item_id=item.id,
                athlete_id=a.id,
                issued_on=TODAY - timedelta(days=5),
                due_on=due,
            )
        )
    db.commit()
    rule = _rule(db, seed, kind="equipment_return", days_before=0, **MAIL)
    found = {i.context.get("days"): i.last_day for i in due_items(db, rule, TODAY)}
    assert set(found.values()) == {TODAY, None}, found


def test_a_late_message_says_of_which_day_it_is(db: Session, seed: Seed) -> None:
    from tests.api.test_notifications import FakeBot, _live

    rule = _rule(db, seed, kind="medical_expiring", **MAIL)
    for key in ("old", "new"):
        delivery.queue(
            db,
            club_id=seed.club.id,
            kind="medical_expiring",
            recipient=delivery.Recipient("telegram", "-100777", broadcast=True),
            rendered=delivery.render("custom", text="Довідка", on=TODAY, days=0),
            key=key,
        )
    db.commit()
    assert rule.id
    now = utcnow()
    db.execute(
        update(Delivery).where(Delivery.dedup_key == "old").values(created_at=now - timedelta(3))
    )
    db.commit()
    bot = FakeBot()
    delivery.dispatch(
        db,
        _live(telegram_bot_token="123:SECRET"),
        "prod",
        channels={"telegram": bot.channel()},
        now=now,
    )
    texts = [str(m["text"]) for m in bot.sent()]
    assert len(texts) == 2
    assert sum("раніше надіслати його не вдалося" in t for t in texts) == 1


def test_a_notice_of_a_training_that_is_over_is_not_sent(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    """The group trains from 18:00 today: until it ends the notice still helps."""
    parent, first, _second, user = _family(app, admin_client, db)
    group, slot = _team(admin_client, db, first)
    _address(db, user)
    _choose(parent, "in_app", "email")
    _cancel(admin_client, group, slot)
    assert admin_client.post(_path(group, slot) + "/notice", json={}).status_code == 200
    ends = admin_client.get(f"/api/v1/groups/{group}").json()["slots"][0]["ends_at"]
    hour, minute = map(int, ends.split(":"))
    after = f"{hour:02d}:{minute + 1:02d}"
    _dispatch(db, TODAY, after)
    assert {d.status for d in _told(db, user)} == {"cancelled"}


def test_the_words_of_the_club_wait_for_the_morning(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """Quiet hours put a message off by the program's own rule: the club's own text is
    not lost by that; nobody waits for it longer than until the morning."""
    parent, *_, user = _family(app, admin_client, db)
    _address(db, user)
    _choose(parent, "email")
    _rule(
        db,
        seed,
        kind="custom",
        days_before=0,
        send_time="09:00",
        custom_text="Збори",
        custom_date=TODAY,
    )
    _scan(db)
    mine = _mine(db, user, channel="email")
    assert mine and {d.last_day for d in mine} == {TODAY}
    stats = _dispatch(db, TODAY, "23:30")
    assert stats["deferred"] == len(mine)
    assert _dispatch(db, TODAY + timedelta(days=1), "10:00")["sent"] == len(mine)


# ---- what people wrote -------------------------------------------------------------------


def test_a_broadcast_does_not_go_on_days_later(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    ids = [person(db, seed, f"Лист{n}", email=f"mail{n}@example.com") for n in range(2)]
    b = send(admin_client, ids)
    long_ago = utcnow() - timedelta(hours=25)
    db.execute(update(Delivery).values(created_at=long_ago, updated_at=long_ago))
    db.commit()
    post = Post(db)
    post.run()
    assert post.letters() == []
    assert {d.last_error for d in deliveries(db)} == {engine.TOO_LATE}
    assert {r.status for r in recipients(db, b)} == {"cancelled"}
    assert stored(db, b).status == "done"
    # The person decides: "send again" does it at once.
    r = admin_client.post(f"/api/v1/broadcasts/{b}/retry", json={})
    assert r.status_code == 200, r.text
    post.run()
    assert len(post.letters()) == 2


def test_a_scheduled_post_does_not_go_days_later(
    admin_client: TestClient,
    seed: Seed,
    db: Session,
    tg: FakeTelegram,  # noqa: F811
) -> None:
    chat = make_chat(db, seed)
    now = utcnow()

    def post(hours: int, **kw: Any) -> str:
        due = now - timedelta(hours=hours)
        row = TgPost(
            club_id=seed.club.id,
            chat_ref_id=chat.id,
            text="Завтра о 18:00",
            scheduled_at=due,
            next_attempt_at=due,
            **{"status": "scheduled", **kw},
        )
        db.add(row)
        db.commit()
        return row.id

    late, soon, queued = post(25), post(3), post(30, status="queued")
    run(db)
    status = {i: db.get(TgPost, i).status for i in (late, soon, queued)}  # type: ignore[union-attr]
    assert status == {late: "error", soon: "sent", queued: "error"}
    assert len(tg.sent()) == 1
    page = admin_client.get(f"/telegram/posts/{late}").text
    assert "не надіслано вчасно" in page
    assert admin_client.post(f"/api/v1/telegram/posts/{late}/retry").status_code == 200
    run(db)
    assert len(tg.sent()) == 2
