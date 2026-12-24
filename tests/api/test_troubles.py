"""The owner is told by the program itself that something of it does not work: once when it
begins, once when it is over (``app/modules/attention/troubles.py``)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import backup, jobs
from app.core.config import Settings
from app.core.db import utcnow
from app.core.models import Club, Role, UserClub
from app.core.storage import storage_settings
from app.modules.attention import troubles
from app.modules.attention.models import AttentionTrouble
from app.modules.attention.sources import SOURCES as CORE_SOURCES
from app.modules.notifications import delivery
from app.modules.notifications.models import Delivery, NotificationPref
from tests.api.conftest_b import disable_module
from tests.api.test_attention import _of
from tests.api.test_storage_monitor import GB, MB, FakeDisk, _low, disk  # noqa: F401
from tests.conftest import ADMIN_PASSWORD, Seed, add_user

NOW = utcnow()
STEP = timedelta(minutes=15)


@pytest.fixture(autouse=True)
def healthy(
    db: Session,
    seed: Seed,
    disk: FakeDisk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """Backups are not looked at in most tests; the club is not a new one."""
    monkeypatch.setattr(backup, "_settings", None)
    seed.club.created_at = NOW - timedelta(days=400)
    db.commit()
    yield


def _told(db: Session) -> list[Delivery]:
    db.expire_all()
    return list(
        db.scalars(
            select(Delivery)
            .where(Delivery.kind == troubles.KIND)
            .order_by(Delivery.created_at, Delivery.id)
        )
    )


def _titles(db: Session) -> list[str]:
    return [d.title for d in _told(db)]


def _break(job_id: str = "membership.daily_check", at: datetime = NOW) -> Path:
    path = storage_settings().data_dir / "jobs" / f"{job_id}.failed"
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = at.timestamp()
    path.write_text(
        f'{{"since": {stamp}, "at": {stamp}, "count": 1, "error": "ValueError"}}', "utf-8"
    )
    return path


def test_one_notice_when_it_begins_and_one_when_it_is_over(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    add_user(db, seed.club, "clubadmin", ADMIN_PASSWORD, Role.ADMIN)  # not the owner
    assert troubles.tell(db, NOW) == 0
    failed = _break()
    for i in range(5):  # one notice, however often it is looked at
        assert troubles.tell(db, NOW + i * STEP) == (1 if i == 0 else 0)
    (first,) = _told(db)
    assert first.recipient_user_id == seed.admin.id and first.channel == "in_app"
    assert first.title == "Перевірка строків абонементів: Не виконується через помилку"
    assert first.link == "/help/troubles"
    assert admin_client.get(first.link).status_code == 200
    assert "ValueError" not in first.title + first.body
    failed.unlink()
    gone = NOW + 5 * STEP
    assert troubles.tell(db, gone) == 0  # not sure yet
    assert troubles.tell(db, gone + timedelta(minutes=61)) == 1
    assert troubles.tell(db, gone + timedelta(hours=5)) == 0
    assert _titles(db)[1] == "Проблему усунуто: Перевірка строків абонементів"
    assert "Не виконується через помилку" in _told(db)[1].body


def test_the_notice_is_shown_in_the_application(
    admin_client: TestClient, coach_client: TestClient, db: Session
) -> None:
    _break()
    troubles.tell(db, NOW)
    from app.modules.notifications.settings import get_notify_settings

    stats = delivery.dispatch(db, get_notify_settings(), "test")
    assert stats["sent"] == 1 and stats["cancelled"] == 0
    page = admin_client.get("/notifications").text
    assert "Перевірка строків абонементів" in page and "Збій у роботі програми" in page
    assert "Перевірка строків абонементів" not in coach_client.get("/notifications").text


def test_what_was_over_before_it_was_told_twice(admin_client: TestClient, db: Session) -> None:
    """Back within twelve hours: silence until they pass, and no end without a beginning."""
    failed = _break()
    troubles.tell(db, NOW)
    failed.unlink()
    troubles.tell(db, NOW + timedelta(hours=1))
    troubles.tell(db, NOW + timedelta(hours=2, minutes=1))
    assert len(_told(db)) == 2
    failed = _break()
    assert troubles.tell(db, NOW + timedelta(hours=3)) == 0
    failed.unlink()
    troubles.tell(db, NOW + timedelta(hours=4))
    assert troubles.tell(db, NOW + timedelta(hours=6)) == 0
    assert len(_told(db)) == 2
    _break()
    assert troubles.tell(db, NOW + timedelta(hours=7)) == 0
    assert troubles.tell(db, NOW + timedelta(hours=12, minutes=1)) == 1  # it lasts


def test_a_short_gap_is_not_an_end(admin_client: TestClient, db: Session) -> None:
    failed = _break()
    troubles.tell(db, NOW)
    failed.unlink()
    troubles.tell(db, NOW + STEP)
    _break()
    troubles.tell(db, NOW + 2 * STEP)
    assert troubles.tell(db, NOW + 9 * STEP) == 0
    assert len(_told(db)) == 1


def test_little_space_and_then_hardly_any(
    admin_client: TestClient,
    db: Session,
    disk: FakeDisk,  # noqa: F811
) -> None:
    _low(disk, 10 * GB)
    assert troubles.tell(db, NOW) == 1
    _low(disk, 9 * GB)
    assert troubles.tell(db, NOW + STEP) == 0
    _low(disk, 500 * MB)
    assert troubles.tell(db, NOW + 2 * STEP) == 1  # new files are refused now
    _low(disk, 10 * GB)
    assert troubles.tell(db, NOW + 3 * STEP) == 0
    _low(disk, 500 * MB)
    assert troubles.tell(db, NOW + 4 * STEP) == 0
    _low(disk, 60 * GB)
    troubles.tell(db, NOW + 5 * STEP)
    assert troubles.tell(db, NOW + 10 * STEP) == 1
    assert _titles(db) == [
        "Диск із даними програми: Місця мало",
        "Диск із даними програми: Критично мало місця",
        "Проблему усунуто: Диск із даними програми",
    ]


def _pref(db: Session, seed: Seed, *channels: str) -> None:
    db.add(
        NotificationPref(
            user_id=seed.admin.id,
            club_id=seed.club.id,
            kinds=["birthday"],  # the choice of reminders is not about alarms
            channels=list(channels),
            email="owner@example.com",
            telegram_chat_id="100",
        )
    )
    db.commit()


def test_by_the_channels_of_the_owner_and_always_inside(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _pref(db, seed, "email", "telegram")
    _break()
    assert troubles.tell(db, NOW) == 1
    assert {(d.channel, d.recipient) for d in _told(db)} == {
        ("in_app", seed.admin.id),
        ("email", "owner@example.com"),
        ("telegram", "100"),
    }


def _delivery(db: Session, seed: Seed, key: str, age: timedelta, **kw: object) -> Delivery:
    values: dict[str, object] = {
        "club_id": seed.club.id,
        "kind": "birthday",
        "channel": "email",
        "recipient": "parent@example.com",
        "title": "Нагадування",
        "dedup_key": key,
        "status": "failed",
        "last_error": "SMTP authentication failed (535)",
        "created_at": NOW - age,
        "updated_at": NOW - age,
    }
    row = Delivery(**{**values, **kw})
    db.add(row)
    db.commit()
    return row


def test_a_channel_that_sends_nothing(admin_client: TestClient, db: Session, seed: Seed) -> None:
    _pref(db, seed, "email", "telegram")
    _delivery(db, seed, "new", timedelta(minutes=30))
    assert troubles.tell(db, NOW) == 0  # the next try may do
    lost = _delivery(db, seed, "old", timedelta(hours=3))
    assert troubles.tell(db, NOW) == 1
    rows = _told(db)
    assert {d.channel for d in rows} == {"in_app", "telegram"}  # not by the broken one
    assert rows[0].title == "Електронна пошта: Повідомлення не надсилаються"
    assert "example.com" not in rows[0].title + rows[0].body and "535" not in rows[0].body
    lost.status, lost.sent_at, lost.last_error = "sent", NOW, None
    db.commit()
    troubles.tell(db, NOW + STEP)
    assert troubles.tell(db, NOW + 6 * STEP) == 1
    assert {d.channel for d in _told(db)[2:]} == {"in_app", "telegram", "email"}


@pytest.mark.parametrize(
    ("channel", "error"),
    [
        ("email", "SMTP: recipient refused"),
        ("telegram", "Telegram 403: Forbidden: bot was blocked by the user"),
        ("telegram", "Telegram 400: Bad Request: chat not found"),
        ("email", "Interrupted"),
    ],
)
def test_one_wrong_address_is_no_alarm(
    admin_client: TestClient, db: Session, seed: Seed, channel: str, error: str
) -> None:
    _delivery(db, seed, "one", timedelta(hours=5), channel=channel, last_error=error)
    assert troubles.tell(db, NOW) == 0
    assert _of(admin_client, "notifications.delivery")  # it is on the page all the same


def test_a_later_success_says_the_channel_works(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _delivery(db, seed, "old", timedelta(hours=5))
    _delivery(db, seed, "ok", timedelta(hours=2), status="sent", last_error=None, sent_at=NOW)
    assert troubles.tell(db, NOW) == 0


def test_a_failed_backup(
    admin_client: TestClient, db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.backup import service

    monkeypatch.setattr(backup, "_settings", settings)
    service._write_status(
        settings,
        attempt=NOW,
        ok=False,
        file=None,
        size=None,
        duration=1.0,
        error="C:/Users/somebody: no space",
    )
    assert troubles.tell(db, NOW) == 1
    (row,) = _told(db)
    assert row.title == "Резервне копіювання: Резервну копію не створено"
    assert row.link == "/admin/backups" and "somebody" not in row.body


def test_a_new_program_is_not_a_failure(
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(backup, "_settings", settings)
    seed.club.created_at = utcnow() - timedelta(hours=2)
    db.commit()
    assert troubles.tell(db, NOW) == 0
    seed.club.created_at = utcnow() - timedelta(days=3)
    db.commit()
    assert _titles(db) == [] and troubles.tell(db, NOW) == 1


def test_the_installation_is_told_of_once_for_all_clubs(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    second = Club(name="Другий клуб", slug="second")
    db.add(second)
    db.flush()
    db.add(UserClub(user_id=seed.admin.id, club_id=second.id, role=Role.ADMIN.value))
    db.commit()
    _break()
    assert troubles.tell(db, NOW) == 1
    assert [d.club_id for d in _told(db)] == [seed.club.id]


def test_without_notifications_it_waits(admin_client: TestClient, db: Session) -> None:
    _break()
    disable_module(admin_client, "notifications")
    assert troubles.tell(db, NOW) == 0
    switch = {"module": "notifications", "role": "*", "enabled": True}
    assert admin_client.put("/api/v1/admin/modules", json=switch).status_code == 204
    assert troubles.tell(db, NOW + STEP) == 1


def test_the_page_switched_off_does_not_silence_the_alarm(
    admin_client: TestClient, db: Session
) -> None:
    disable_module(admin_client, "attention")
    _break()
    assert troubles.tell(db, NOW) == 1


def test_a_source_that_cannot_answer_ends_nothing(
    admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    failed = _break()
    troubles.tell(db, NOW)
    failed.unlink()
    found = troubles.installed_sources()

    def boom(_q: object) -> list[object]:
        raise RuntimeError("Somebody")

    from dataclasses import replace

    broken = [(m, replace(s, troubles=boom) if s.troubles else s) for m, s in found]
    monkeypatch.setattr(troubles, "installed_sources", lambda: broken)
    for i in range(1, 10):
        assert troubles.tell(db, NOW + i * STEP) == 0
    row = db.scalar(select(AttentionTrouble))
    assert row is not None and row.ended_at is None and row.gone_at is None


def test_the_failing_job_on_the_page(admin_client: TestClient, coach_client: TestClient) -> None:
    assert _of(admin_client, "attention.jobs") == []
    _break("cloud.verify")
    (item,) = _of(admin_client, "attention.jobs")
    assert item["subject"] == "Перевірка копій у хмарі" and item["tone"] == "danger"
    assert item["href"] == "/help/troubles"
    assert _of(coach_client, "attention.jobs") == []
    job = jobs.ScheduledJob("cloud.verify", lambda: None, {"hour": 4, "minute": 30})
    jobs.run_job(storage_settings(), job, manual=True)
    assert _of(admin_client, "attention.jobs") == []


def test_a_clock_that_was_ahead_does_not_silence(admin_client: TestClient, db: Session) -> None:
    failed = _break()
    troubles.tell(db, NOW + timedelta(days=30))
    failed.unlink()
    troubles.tell(db, NOW + timedelta(days=30, hours=1))
    troubles.tell(db, NOW + timedelta(days=30, hours=3))
    _break()
    assert troubles.tell(db, NOW) == 1


def test_only_the_program_itself_is_told_of() -> None:
    from app.core.modules.registry import registry

    assert registry is not None
    found = {s.key for _m, s in troubles.installed_sources() if s.troubles}
    assert found == {
        "attention.backup",
        "attention.jobs",
        "cloud.failure",
        "notifications.delivery",
        "storage_monitor.space",
        "telegram_hub.failure",
    }
    assert {s.key for s in CORE_SOURCES if s.troubles} <= found
