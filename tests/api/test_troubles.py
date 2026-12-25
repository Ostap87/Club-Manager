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
from app.modules.notifications.models import Delivery, Notification, NotificationPref
from tests.api.conftest_b import disable_module
from tests.api.test_attention import _of
from tests.api.test_storage_monitor import GB, MB, FakeDisk, _low, disk  # noqa: F401
from tests.conftest import ADMIN_PASSWORD, Seed, add_user

NOW = utcnow()  # of each test anew (``healthy``): the sources look at the real clock
STEP = timedelta(minutes=15)


@pytest.fixture(autouse=True)
def healthy(
    db: Session,
    seed: Seed,
    disk: FakeDisk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """Backups are not looked at in most tests; the club is not a new one."""
    monkeypatch.setitem(globals(), "NOW", utcnow())
    monkeypatch.setattr(backup, "_settings", None)
    seed.club.created_at = NOW - timedelta(days=400)
    db.commit()
    yield


def _told(db: Session) -> list[Notification]:
    db.expire_all()
    return list(
        db.scalars(
            select(Notification)
            .where(Notification.kind == troubles.KIND)
            .order_by(Notification.created_at, Notification.id)
        )
    )


def _outside(db: Session) -> list[Delivery]:
    db.expire_all()
    return list(
        db.scalars(
            select(Delivery)
            .where(Delivery.kind == troubles.KIND)
            .order_by(Delivery.created_at, Delivery.id)
        )
    )


def _tell(db: Session, now: datetime | None = None) -> int:
    """Two looks a quarter of an hour apart, the second at ``now``."""
    now = now or NOW
    return troubles.tell(db, now - STEP) + troubles.tell(db, now)


def _titles(db: Session) -> list[str]:
    return [d.title for d in _told(db)]


def _break(job_id: str = "membership.daily_check", at: datetime | None = None) -> Path:
    path = storage_settings().data_dir / "jobs" / f"{job_id}.failed"
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = (at or NOW).timestamp()
    path.write_text(
        f'{{"since": {stamp}, "at": {stamp}, "count": 1, "error": "ValueError"}}', "utf-8"
    )
    return path


def test_one_notice_when_it_begins_and_one_when_it_is_over(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    add_user(db, seed.club, "clubadmin", ADMIN_PASSWORD, Role.ADMIN)  # not the owner
    assert _tell(db) == 0
    failed = _break()
    for i in range(6):  # not at the first look, then one, however often it is looked at
        assert troubles.tell(db, NOW + (i - 1) * STEP) == (1 if i == 1 else 0)
    (first,) = _told(db)
    assert first.user_id == seed.admin.id and _outside(db) == []
    assert first.title == "Перевірка строків абонементів: Не виконується через помилку"
    assert first.link == "/help/troubles"
    assert admin_client.get(first.link).status_code == 200
    assert "ValueError" not in first.title + first.body
    failed.unlink()
    gone = NOW + 5 * STEP
    assert troubles.tell(db, gone) == 0  # not sure yet
    assert troubles.tell(db, gone + timedelta(minutes=61)) == 1
    assert troubles.tell(db, gone + timedelta(hours=5)) == 0
    assert _titles(db)[1] == "Проблеми більше немає: Перевірка строків абонементів"
    assert "Не виконується через помилку" in _told(db)[1].body


def test_the_notice_is_shown_in_the_application(
    admin_client: TestClient, coach_client: TestClient, db: Session
) -> None:
    """At once and not by the queue: the queue may be what does not work."""
    _break("notifications.dispatch")
    _break()
    assert _tell(db) == 1  # a frequent job may stumble once
    page = admin_client.get("/notifications").text
    assert "Перевірка строків абонементів" in page and "Збій у роботі програми" in page
    assert "Перевірка строків абонементів" not in coach_client.get("/notifications").text


def test_what_was_over_before_it_was_told_twice(admin_client: TestClient, db: Session) -> None:
    """Back within twelve hours: silence until they pass, and no end without a beginning."""
    failed = _break()
    _tell(db)
    failed.unlink()
    troubles.tell(db, NOW + timedelta(hours=1))
    troubles.tell(db, NOW + timedelta(hours=2, minutes=1))
    assert len(_told(db)) == 2
    failed = _break()
    assert _tell(db, NOW + timedelta(hours=3)) == 0
    failed.unlink()
    troubles.tell(db, NOW + timedelta(hours=4))
    assert troubles.tell(db, NOW + timedelta(hours=6)) == 0
    assert len(_told(db)) == 2
    _break()
    assert _tell(db, NOW + timedelta(hours=7)) == 0
    assert troubles.tell(db, NOW + timedelta(hours=12, minutes=1)) == 1  # it lasts


def test_a_short_gap_is_not_an_end(admin_client: TestClient, db: Session) -> None:
    failed = _break()
    _tell(db)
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
    assert _tell(db) == 1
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
        "Проблеми більше немає: Диск із даними програми",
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
    assert _tell(db) == 1
    assert len(_told(db)) == 1
    assert {(d.channel, d.recipient) for d in _outside(db)} == {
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
    assert _tell(db) == 0  # the next try may do
    lost = _delivery(db, seed, "old", timedelta(hours=3))
    assert _tell(db) == 1
    assert {d.channel for d in _outside(db)} == {"telegram"}  # not by the broken one
    rows = _told(db)
    assert rows[0].title == "Сповіщення електронною поштою: Не надсилаються"
    assert "example.com" not in rows[0].title + rows[0].body and "535" not in rows[0].body
    lost.status, lost.sent_at, lost.last_error = "sent", NOW, None
    db.commit()
    troubles.tell(db, NOW + STEP)
    assert troubles.tell(db, NOW + 6 * STEP) == 1
    assert len(_told(db)) == 2


def test_a_test_letter_that_was_accepted(admin_client: TestClient, db: Session, seed: Seed) -> None:
    from app.core.audit.service import record

    _delivery(db, seed, "old", timedelta(hours=3))
    for result, told in (("error", 1), ("accepted", 0)):
        record(
            db,
            "mail_club_test",
            "club_mail",
            seed.club.id,
            changes={"result": result},
            club_id=seed.club.id,
        )
        db.commit()
        assert _tell(db, utcnow() + timedelta(seconds=1)) == told
    assert troubles.tell(db, utcnow() + timedelta(hours=2)) == 1


def test_a_letter_refused_for_its_words_is_no_alarm(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _delivery(db, seed, "one", timedelta(hours=5), last_error="SMTP smtp 554")
    assert _tell(db) == 0
    _delivery(
        db, seed, "two", timedelta(hours=5), last_error="SMTP smtp 554", recipient="b@example.com"
    )
    assert _tell(db) == 1


def _hear(db: Session, status: str) -> None:
    for d in _outside(db):
        d.status = status
        d.next_attempt_at = NOW if status == "failed" else None
    db.commit()


@pytest.mark.parametrize("heard", [True, False])
def test_no_beginning_after_the_end(
    admin_client: TestClient, db: Session, seed: Seed, heard: bool
) -> None:
    """The mail was down too: a beginning still in the queue is taken back, and who did not
    hear of the beginning is not told of the end."""
    _pref(db, seed, "email")
    failed = _break()
    assert _tell(db) == 1
    _hear(db, "sent" if heard else "failed")
    failed.unlink()
    troubles.tell(db, NOW + STEP)
    assert troubles.tell(db, NOW + 6 * STEP) == 1
    rows = _outside(db)
    assert [d.status for d in rows] == (["sent", "queued"] if heard else ["cancelled"])
    assert len(_told(db)) == 2


def test_urgent_now_is_told_at_once(
    admin_client: TestClient,
    db: Session,
    disk: FakeDisk,  # noqa: F811
) -> None:
    _low(disk, 10 * GB)
    _tell(db)
    _low(disk, 60 * GB)
    troubles.tell(db, NOW + STEP)
    troubles.tell(db, NOW + 6 * STEP)
    _low(disk, 500 * MB)  # within twelve hours, and new files are refused
    assert _tell(db, NOW + 9 * STEP) == 1


def test_the_bot_is_one_problem(
    admin_client: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.modules.telegram_hub import attention as hub

    monkeypatch.setattr(hub, "bot_down", lambda _s: True)
    error = "Telegram 401: Unauthorized"
    _delivery(db, seed, "t", timedelta(hours=5), channel="telegram", last_error=error)
    assert _tell(db) == 1
    assert _titles(db) == ["Telegram: Бот не відповідає"]


def test_an_administrator_who_is_no_longer_the_owner(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    from app.modules.notifications.settings import get_notify_settings

    _pref(db, seed, "email")
    _break()
    _tell(db)
    seed.admin.is_superadmin = False
    db.commit()
    stats = delivery.dispatch(db, get_notify_settings(), "test")
    assert stats["cancelled"] == 1 and stats["sent"] == 0


def test_a_disk_that_does_not_answer(
    admin_client: TestClient,
    db: Session,
    disk: FakeDisk,  # noqa: F811
) -> None:
    _low(disk, 10 * GB)
    _tell(db)
    disk.total = 0
    _low(disk, 0)
    for i in range(1, 8):
        assert troubles.tell(db, NOW + i * STEP) == 0


def test_a_program_that_makes_no_backups_itself(
    admin_client: TestClient, db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.modules.attention import sources

    monkeypatch.setattr(backup, "_settings", settings)
    monkeypatch.setattr(sources, "backup_job", lambda _s: None)
    assert _tell(db) == 0


def test_files_the_cloud_does_not_take(admin_client: TestClient, db: Session, seed: Seed) -> None:
    """Each failed try is written into the file, the account knows nothing of it."""
    from app.modules.cloud.models import CloudAccount, CloudObject

    db.add(
        CloudAccount(
            club_id=seed.club.id, provider="google_drive", status="connected", folder_ids={}
        )
    )
    file = CloudObject(
        club_id=seed.club.id,
        storage_key="backups/a.zip",
        area="backups",
        status="queued",
        attempts=4,
        last_error="network",
    )
    db.add(file)
    db.commit()
    assert _tell(db) == 0
    file.attempts = 5
    db.commit()
    assert _tell(db) == 1
    assert _titles(db) == ["Google Диск: Файли не копіюються в хмару"]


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
    assert _tell(db) == 0
    assert _of(admin_client, "notifications.delivery")  # it is on the page all the same


def test_a_later_success_says_the_channel_works(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _delivery(db, seed, "old", timedelta(hours=5))
    _delivery(db, seed, "ok", timedelta(hours=2), status="sent", last_error=None, sent_at=NOW)
    assert _tell(db) == 0


def _makes_backups(monkeypatch: pytest.MonkeyPatch) -> None:
    """They are switched off in the tests."""
    from app.modules.attention import sources

    job = jobs.ScheduledJob("core.backup", lambda: None, {"hour": 3, "minute": 0})
    monkeypatch.setattr(sources, "backup_job", lambda _s: job)


def test_a_failed_backup(
    admin_client: TestClient, db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.backup import service

    monkeypatch.setattr(backup, "_settings", settings)
    _makes_backups(monkeypatch)
    service._write_status(
        settings,
        attempt=NOW,
        ok=False,
        file=None,
        size=None,
        duration=1.0,
        error="C:/Users/somebody: no space",
    )
    assert _tell(db) == 1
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
    _makes_backups(monkeypatch)
    seed.club.created_at = utcnow() - timedelta(hours=2)
    db.commit()
    assert _tell(db) == 0
    seed.club.created_at = utcnow() - timedelta(days=3)
    db.commit()
    assert _tell(db) == 1


def test_the_installation_is_told_of_once_for_all_clubs(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    second = Club(name="Другий клуб", slug="second", created_at=utcnow())
    db.add(second)
    db.flush()
    db.add(UserClub(user_id=seed.admin.id, club_id=second.id, role=Role.ADMIN.value))
    db.commit()
    _break()
    _pref(db, seed, "email")
    assert _tell(db) == 1
    # The bell shows one club at a time; outside the program it is one message.
    assert {d.club_id for d in _told(db)} == {seed.club.id, second.id} and len(_told(db)) == 2
    assert [d.club_id for d in _outside(db)] == [seed.club.id]


def test_another_club_tells_when_the_first_cannot(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    second = Club(name="Другий клуб", slug="second", created_at=utcnow())
    db.add(second)
    db.flush()
    db.add(UserClub(user_id=seed.admin.id, club_id=second.id, role=Role.ADMIN.value))
    db.commit()
    disable_module(admin_client, "notifications")
    _break()
    assert _tell(db) == 1
    assert [d.club_id for d in _told(db)] == [second.id]


def test_without_notifications_it_waits(admin_client: TestClient, db: Session) -> None:
    _break()
    disable_module(admin_client, "notifications")
    assert _tell(db) == 0
    switch = {"module": "notifications", "role": "*", "enabled": True}
    assert admin_client.put("/api/v1/admin/modules", json=switch).status_code == 204
    assert _tell(db, NOW + 2 * STEP) == 1


def test_the_page_switched_off_does_not_silence_the_alarm(
    admin_client: TestClient, db: Session
) -> None:
    disable_module(admin_client, "attention")
    _break()
    assert _tell(db) == 1


def test_a_source_that_cannot_answer_ends_nothing(
    admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    failed = _break()
    _tell(db)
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
    _tell(db, NOW + timedelta(days=30))
    failed.unlink()
    troubles.tell(db, NOW + timedelta(days=30, hours=1))
    troubles.tell(db, NOW + timedelta(days=30, hours=3))
    _break()
    assert _tell(db) == 1


def test_only_the_program_itself_is_told_of() -> None:
    from app.core.modules.registry import registry

    assert registry is not None
    found = {s.key for _m, s in troubles.installed_sources() if s.troubles}
    assert found == {
        "attention.backup",
        "attention.jobs",
        "cloud.failure",
        "mail.mailbox",
        "notifications.delivery",
        "storage_monitor.space",
        "telegram_hub.failure",
    }
    assert {s.key for s in CORE_SOURCES if s.troubles} <= found


@pytest.mark.parametrize("first_tells", [True, False])
def test_another_club_goes_on_with_it(
    admin_client: TestClient, db: Session, seed: Seed, first_tells: bool
) -> None:
    """Notifications switched on or off in the club that comes first: the problem lasts, so
    it neither begins again nor is over."""
    second = Club(name="Другий клуб", slug="second", created_at=utcnow())
    db.add(second)
    db.flush()
    db.add(UserClub(user_id=seed.admin.id, club_id=second.id, role=Role.ADMIN.value))
    db.commit()

    def switch(on: bool) -> None:
        data = {"module": "notifications", "role": "*", "enabled": on}
        assert admin_client.put("/api/v1/admin/modules", json=data).status_code == 204

    failed = _break()
    switch(first_tells)
    assert _tell(db) == 1
    switch(not first_tells)
    for i in range(1, 9):
        assert troubles.tell(db, NOW + i * STEP) == 0, i
    failed.unlink()
    assert [troubles.tell(db, NOW + i * STEP) for i in range(9, 15)].count(1) == 1


def test_the_owners_notices_in_the_delivery_log(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """An administrator of the club who may read the log sees neither them nor the address."""
    from app.core.context import Actor, ClubContext
    from app.modules.notifications.service import DeliveryLog, NotFound

    _pref(db, seed, "email")
    _break()
    _tell(db)
    (d,) = _outside(db)
    for owner in (True, False):
        ctx = ClubContext(seed.club.id, Actor(seed.admin.id, "A", seed.club.id, Role.ADMIN, owner))
        log = DeliveryLog(db, ctx)
        assert len(log.list()) == len(log.counts()) == int(owner)
        if owner:
            assert log.get(d.id).id == d.id
        else:
            with pytest.raises(NotFound):
                log.retry(d.id)


def test_two_refused_letters_of_a_batch_that_arrived(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """They are tried again after the others arrived, which is no failure of the mail."""
    now = utcnow()
    for i, status in enumerate(["sent", "failed", "failed"]):
        _delivery(
            db,
            seed,
            f"b{i}",
            timedelta(hours=5),
            status=status,
            recipient=f"p{i}@example.com",
            updated_at=now,  # tried again a moment ago
            sent_at=now - timedelta(hours=4) if status == "sent" else None,
            last_error=None if status == "sent" else "SMTP smtp 554",
        )
    assert _tell(db) == 0
