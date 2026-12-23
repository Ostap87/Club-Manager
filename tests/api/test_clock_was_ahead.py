"""The server's clock was ahead for a while and is right again: a mark or a row dated in
the future must not stand for today. (The limits of the public forms and of the cabinets
are checked next to the tests of the limits themselves.)"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.context import Actor, ClubContext
from app.core.db import utcnow
from app.core.models import ChangeRequest, Role
from app.core.storage import space
from app.modules.athletes import selfedit
from app.modules.cloud import sync
from app.modules.cloud.models import CloudAccount
from app.modules.notifications import cabinet
from app.modules.notifications.delivery import Recipient, dispatch, told_since
from app.modules.notifications.models import Delivery
from app.modules.notifications.settings import NotifySettings
from app.modules.telegram_hub import updates, worker
from app.modules.telegram_hub.models import TgChat, TgRequest
from tests.api.test_cloud import FakeGoogle, _connect, fake  # noqa: F401
from tests.api.test_telegram_hub import FakeTelegram, make_chat, poll, run, tg  # noqa: F401
from tests.api.test_telegram_requests import group, group_msg
from tests.conftest import Seed

AHEAD = timedelta(days=30)


def test_requests_of_the_profile(db: Session, seed: Seed) -> None:
    user = seed.coach.id
    for moment in (utcnow(), utcnow() + AHEAD):
        db.add(
            ChangeRequest(
                club_id=seed.club.id,
                entity_type=selfedit.ENTITY,
                action="update",
                requested_by=user,
                requested_at=moment,
            )
        )
    db.commit()
    ctx = ClubContext(actor=Actor(user, "A", seed.club.id, Role.ATHLETE), club_id=seed.club.id)
    assert selfedit._filed_today(db, ctx) == 1


def _delivery(db: Session, seed: Seed, key: str, moment: Any) -> None:
    db.add(
        Delivery(
            club_id=seed.club.id,
            kind="my_message",
            channel="email",
            recipient="one@example.com",
            recipient_user_id=seed.coach.id,
            athlete_id="A",
            title="T",
            link="/my",
            dedup_key=key,
            created_at=moment,
        )
    )
    db.commit()


def test_notices(db: Session, seed: Seed) -> None:
    def told() -> bool:
        recipient = Recipient("email", "one@example.com")
        since = utcnow() - timedelta(minutes=10)
        return told_since(db, seed.club.id, "my_message", "/my", recipient, since)

    def capped() -> bool:
        return cabinet.over_cap(db, seed.coach.id, "email", 1, utcnow(), "Europe/Kyiv")

    _delivery(db, seed, "ahead", utcnow() + AHEAD)
    assert (told(), capped()) == (False, False)
    _delivery(db, seed, "now", utcnow())
    assert (told(), capped()) == (True, True)


def test_the_next_attempt_of_a_notice(app: Any, db: Session, seed: Seed) -> None:
    moment = utcnow()
    # The night's wait and the longest pause between attempts are kept; no wait is longer.
    for key, wait in (("night", timedelta(hours=12)), ("ahead", AHEAD)):
        _delivery(db, seed, key, moment)
        row = db.scalars(select(Delivery).where(Delivery.dedup_key == key)).one()
        row.channel, row.recipient, row.athlete_id = "in_app", seed.coach.id, None
        row.next_attempt_at = moment + wait
        db.commit()
    dispatch(db, NotifySettings(dry_run=True), "test", now=moment)
    db.expire_all()
    waiting = db.scalars(select(Delivery).where(Delivery.next_attempt_at.is_not(None))).all()
    assert [d.dedup_key for d in waiting] == ["night"]


def test_questions_of_a_group(
    db: Session,
    seed: Seed,
    tg: FakeTelegram,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(updates, "REQUESTS_PER_DAY", 1)
    chat = group(db, seed, allow_requests=True)
    db.add(
        TgRequest(club_id=seed.club.id, chat_ref_id=chat.id, text="?", created_at=utcnow() + AHEAD)
    )
    db.commit()
    tg.updates = [group_msg(1, "/ask Коли виїзд?"), group_msg(2, "/ask Ще")]
    poll(db, tg)
    assert db.scalar(select(func.count()).select_from(TgRequest)) == 2


def test_the_state_of_the_bot_and_of_a_chat(
    db: Session,
    seed: Seed,
    tg: FakeTelegram,  # noqa: F811
) -> None:
    later = utcnow() + AHEAD
    worker._set(db, worker.STATUS_KEY, json.dumps({"checked_at": later.isoformat(), "ok": True}))
    make_chat(db, seed, can_post=False, last_error="x", checked_at=later)
    run(db)
    checked = worker._moment(worker.bot_status(db).get("checked_at"))
    assert checked is not None and checked < utcnow() + timedelta(hours=1)
    chat = db.scalars(select(TgChat)).one()
    assert chat.checked_at is not None
    assert chat.checked_at.replace(tzinfo=None) < (later - timedelta(days=1)).replace(tzinfo=None)


def test_the_room_in_the_cloud(
    admin_client: TestClient,
    db: Session,
    fake: FakeGoogle,  # noqa: F811
) -> None:
    _connect(admin_client, db, fake)
    account = db.scalars(select(CloudAccount)).one()
    account.quota_checked_at, account.quota_used = utcnow() + AHEAD, 1
    db.commit()
    sync.run_sync(db)
    db.refresh(account)
    assert account.quota_used == fake.quota_usage


def test_the_room_on_the_disk(app: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    space.clear_cache()
    real: Callable[[], float] = space.time.time
    with monkeypatch.context() as m:
        m.setattr(space.time, "time", lambda: real() + AHEAD.total_seconds())
        first = space.space_status(app.state.settings)
    second = space.space_status(app.state.settings)
    assert second.checked_at < first.checked_at
    assert space.space_status(app.state.settings) is second
