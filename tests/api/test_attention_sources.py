"""The sources of «Потребує уваги» outside the athlete's papers: letters, notices,
Telegram, the cloud, unanswered people, backups and the disk. Each one: a condition gives
an item, a removed condition takes it away; and who does not see it."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import backup
from app.core.backup import mirror
from app.core.config import Settings
from app.core.db import utcnow
from app.core.models import Club, Role
from app.modules.attention import sources as backup_source
from app.modules.cloud.models import CloudAccount, CloudObject
from app.modules.mail.models import Mailbox, MailboxShare, MailOutbox
from app.modules.messages.models import CabinetMessage
from app.modules.notifications.models import Delivery
from app.modules.telegram_hub import worker
from app.modules.telegram_hub.bot import BotError
from app.modules.telegram_hub.models import TgConversation, TgMessage, TgPost, TgRequest
from app.modules.trials.models import Trial
from tests.api.conftest_b import athlete, club, disable_module, set_level
from tests.api.test_attention import _all, _decide, _of
from tests.api.test_membership import _membership, _plan
from tests.api.test_storage_monitor import GB, FakeDisk, _low, disk  # noqa: F401
from tests.api.test_telegram_hub import _linked, make_chat
from tests.conftest import ADMIN_PASSWORD, Seed, add_user, web_login

LONG_AGO = timedelta(hours=80)  # over the default 72 hours
RECENTLY = timedelta(hours=60)
# What belongs to the machine and not to a club.
INSTALLATION = {"attention.backup", "storage_monitor.space"}
SECRET = "535 5.7.8 token=abc123 at mail.internal"


@pytest.fixture
def manager(app: FastAPI, db: Session, seed: Seed) -> Iterator[TestClient]:
    """An administrator without the rights only the super-administrator gives."""
    add_user(db, seed.club, "manager", ADMIN_PASSWORD, Role.ADMIN)
    with TestClient(app) as c:
        web_login(c, "manager", ADMIN_PASSWORD)
        yield c


def _put(db: Session, *rows: Any) -> None:
    db.add_all(rows)
    db.commit()


# ---- mail ----------------------------------------------------------------------------------


def _mailbox(db: Session, seed: Seed, owner: str, **kw: Any) -> Mailbox:
    box = Mailbox(
        club_id=seed.club.id,
        owner_user_id=owner,
        display_name="Скринька",
        address="box@example.com",
        imap_host="imap.example.com",
        smtp_host="smtp.example.com",
        username="box@example.com",
        **{"status": "ok", **kw},
    )
    _put(db, box)
    return box


def _letter(db: Session, box: Mailbox, age: timedelta = timedelta(0), **kw: Any) -> MailOutbox:
    letter = MailOutbox(
        club_id=box.club_id,
        mailbox_id=box.id,
        to_addrs=["one@example.com", "two@example.com"],
        subject="Лист",
        created_at=utcnow() - age,
        updated_at=utcnow() - age,
        **kw,
    )
    _put(db, letter)
    return letter


def test_letters_until_they_are_sent(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    box = _mailbox(db, seed, seed.admin.id)
    failed = _letter(db, box, status="error", last_error="recipients_550")
    late = _letter(db, box, timedelta(hours=2), status="queued")
    _letter(db, box, timedelta(minutes=5), status="queued")  # on its way
    items = {i["key"]: i for i in _of(admin_client, "mail.letter")}
    assert set(items) == {failed.id, late.id}
    late.updated_at = utcnow()  # "send again" a moment ago: give it time
    db.commit()
    assert {i["key"] for i in _of(admin_client, "mail.letter")} == {failed.id}
    late.updated_at = late.created_at
    db.commit()
    assert items[failed.id]["title"] == "Лист не надіслано"
    assert items[failed.id]["subject"] == "one@example.com +1"
    assert "адресу одержувача" in items[failed.id]["detail"]
    assert items[late.id]["title"] == "Лист досі не надіслано"
    assert (items[failed.id]["tone"], items[late.id]["tone"]) == ("danger", "warning")
    assert items[failed.id]["href"] == f"/mail?mb={box.id}"
    assert admin_client.get(items[failed.id]["href"]).status_code == 200
    # A mailbox is its owner's: the coach sees nothing, a reader cannot send again.
    set_level(admin_client, seed, "mail", "write")
    share = MailboxShare(
        club_id=seed.club.id,
        mailbox_id=box.id,
        owner_user_id=seed.admin.id,
        grantee_user_id=seed.coach.id,
        level="read",
    )
    assert _of(coach_client, "mail.letter") == []
    _put(db, share)
    assert _of(coach_client, "mail.letter") == []
    share.level = "write"
    db.commit()
    assert len(_of(coach_client, "mail.letter")) == 2
    # Failed again after another try: solved no more.
    assert _decide(admin_client, "resolve", items[failed.id]).status_code == 200
    assert {i["key"] for i in _of(admin_client, "mail.letter")} == {late.id}
    failed.updated_at = utcnow() + timedelta(seconds=5)
    db.commit()
    assert len(_of(admin_client, "mail.letter")) == 2
    for letter in (failed, late):
        letter.status = "sent"
        letter.sent_at = utcnow()
    db.commit()
    assert _of(admin_client, "mail.letter") == []


def test_mailbox_until_it_connects(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    set_level(admin_client, seed, "mail", "write")
    box = _mailbox(db, seed, seed.coach.id, status="auth", last_error="auth_535")
    [item] = _of(coach_client, "mail.mailbox")
    assert (item["subject"], item["tone"]) == ("box@example.com", "danger")
    assert "пароль" in item["detail"] and coach_client.get(item["href"]).status_code == 200
    assert _of(admin_client, "mail.mailbox") == []  # private, also for the administrator
    box.status, box.last_error, box.attempts = "error", "timeout", 1
    db.commit()
    assert _of(coach_client, "mail.mailbox") == []  # it will try again by itself
    box.attempts = 4
    db.commit()
    [item] = _of(coach_client, "mail.mailbox")
    assert item["tone"] == "warning"
    box.status = "ok"
    db.commit()
    assert _of(coach_client, "mail.mailbox") == []


# ---- the club's notices --------------------------------------------------------------------


def _delivery(db: Session, seed: Seed, n: int, **kw: Any) -> Delivery:
    values: dict[str, Any] = {"channel": "email", "status": "failed", "last_error": SECRET, **kw}
    row = Delivery(
        club_id=seed.club.id,
        kind="test",
        recipient="one@example.com",
        title="Нагадування",
        dedup_key=f"key-{n}",
        **values,
    )
    _put(db, row)
    return row


def test_notices_until_they_are_delivered(
    admin_client: TestClient, manager: TestClient, db: Session, seed: Seed
) -> None:
    rows = [_delivery(db, seed, n) for n in range(2)]
    rows.append(_delivery(db, seed, 2, channel="telegram"))
    past, soon = utcnow() - timedelta(hours=3), utcnow() + timedelta(hours=3)
    rows.append(_delivery(db, seed, 3, status="queued", next_attempt_at=past))
    _delivery(db, seed, 4, next_attempt_at=soon)  # will be tried again by itself
    _delivery(db, seed, 5, status="queued", next_attempt_at=soon)  # quiet hours
    _delivery(db, seed, 6, status="cancelled")
    _delivery(db, seed, 7, created_at=utcnow() - timedelta(days=40))  # history
    items = {i["key"]: i for i in _of(admin_client, "notifications.delivery")}
    assert set(items) == {"failed:email", "failed:telegram", "delayed:email"}
    assert items["failed:email"]["detail"] == "2 повідомлення"
    assert items["failed:telegram"]["subject"] == "Telegram"
    assert admin_client.get(items["failed:email"]["href"]).status_code == 200
    # The settings of the club's mail are not open to this administrator.
    assert _of(manager, "notifications.delivery") == []
    assert "token=" not in admin_client.get("/attention").text
    for row in rows:
        row.status, row.next_attempt_at = "sent", None
    db.commit()
    assert _of(admin_client, "notifications.delivery") == []


# ---- Telegram ------------------------------------------------------------------------------


def _message(db: Session, conv: TgConversation, age: timedelta, direction: str = "in") -> TgMessage:
    msg = TgMessage(
        club_id=conv.club_id,
        conversation_id=conv.id,
        direction=direction,
        text="Текст розмови",
        created_at=utcnow() - age,
        status="sent" if direction == "out" else None,
    )
    _put(db, msg)
    return msg


def test_telegram_message_until_it_is_answered(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    mine = athlete(admin_client, "Свій", club(admin_client, "Мій", [seed.coach.id]))
    other = athlete(admin_client, "Чужий", club(admin_client, "Чужий"))
    convs = [_linked(db, seed, aid, str(100 + n)) for n, aid in enumerate((mine, other))]
    for conv in convs:
        _message(db, conv, timedelta(hours=100))
        _message(db, conv, timedelta(hours=90), "out")
        _message(db, conv, RECENTLY)
    assert _of(admin_client, "telegram_hub.unanswered") == []  # 60 hours: not yet
    for conv in convs:
        _message(db, conv, LONG_AGO)
    items = _of(admin_client, "telegram_hub.unanswered")
    assert {i["key"] for i in items} == {c.id for c in convs}
    assert "Текст розмови" not in str(items)
    assert admin_client.get(items[0]["href"]).status_code == 200
    assert _of(coach_client, "telegram_hub.unanswered") == []  # no right
    set_level(admin_client, seed, "telegram", "read")
    set_level(admin_client, seed, "athlete.contacts", "read")
    [item] = _of(coach_client, "telegram_hub.unanswered")
    assert item["key"] == convs[0].id and "Свій" in item["subject"]
    # A reply that failed is no answer, and is an item of its own.
    reply = _message(db, convs[0], timedelta(minutes=1), "out")
    assert _of(coach_client, "telegram_hub.unanswered") == []
    reply.status, reply.last_error = "error", SECRET
    db.commit()
    assert len(_of(coach_client, "telegram_hub.unanswered")) == 1
    [failed] = _of(coach_client, "telegram_hub.failure")
    assert failed["title"] == "Відповідь у Telegram не надіслано" and SECRET not in str(failed)
    assert failed["href"] == f"/telegram?c={convs[0].id}"
    # Written anew and delivered: neither waits any more.
    _message(db, convs[0], timedelta(0), "out")
    assert _of(coach_client, "telegram_hub.failure") == []
    assert _of(coach_client, "telegram_hub.unanswered") == []


def test_a_shared_contact_is_not_a_question(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    aid = athlete(admin_client, "Свій", club(admin_client, "Дім"))
    row = _message(db, _linked(db, seed, aid, "100"), LONG_AGO)
    assert len(_of(admin_client, "telegram_hub.unanswered")) == 1
    row.text = ""
    db.commit()
    assert _of(admin_client, "telegram_hub.unanswered") == []
    row.media_kind = "photo"
    db.commit()
    assert len(_of(admin_client, "telegram_hub.unanswered")) == 1


class _Bot:
    """Telegram as the worker sees it: up, unreachable or refusing the token."""

    dry_run, configured = False, True

    def __init__(self) -> None:
        self.error: BotError | None = None
        self.asked = 0

    def _ask(self) -> None:
        self.asked += 1
        if self.error:
            raise self.error

    def get_me(self) -> dict[str, Any]:
        self._ask()
        return {"id": 1, "username": "club_bot"}

    def webhook_url(self) -> str:
        return ""

    def get_chat(self, chat_id: str) -> dict[str, Any]:
        self._ask()
        return {"id": chat_id, "type": "channel", "title": "Канал"}

    def get_member(self, chat_id: str, user_id: int) -> dict[str, Any]:
        return {"status": "administrator", "can_post_messages": True}


def test_the_state_of_the_bot_is_todays(admin_client: TestClient, db: Session, seed: Seed) -> None:
    start = utcnow() - timedelta(hours=5)
    before = start - timedelta(hours=1)
    chat = make_chat(db, seed, last_error=SECRET, can_post=False, checked_at=before)
    bot: Any = _Bot()

    def run(hours: float) -> list[str]:
        worker.process(db, bot, start + timedelta(hours=hours))
        db.commit()
        return [i["key"] for i in _of(admin_client, "telegram_hub.failure")]

    # Nobody pressed "check": the worker asks, and the old error of the chat goes away.
    assert run(0) == []
    db.refresh(chat)
    assert chat.last_error is None and chat.can_post
    asked = bot.asked
    assert run(0.1) == [] and bot.asked == asked  # not on every run
    bot.error = BotError("401 Unauthorized")
    assert run(1) == ["bot"]
    bot.configured = False  # the token was taken away: nothing to repair
    assert run(1.1) == []
    bot.configured = True
    assert run(1.2) == ["bot"]
    bot.error = None
    assert run(2) == []
    bot.error = BotError("timeout")
    assert run(4.9) == []  # a short break in the connection
    status = worker.bot_status(db) | {"failing_since": start.isoformat()}
    worker._set(db, worker.STATUS_KEY, json.dumps(status))
    db.commit()
    assert [i["key"] for i in _of(admin_client, "telegram_hub.failure")] == ["bot"]
    status["error"] = worker.NOT_SET  # not set up is not broken
    worker._set(db, worker.STATUS_KEY, json.dumps(status))
    db.commit()
    assert _of(admin_client, "telegram_hub.failure") == []


def test_a_group_is_news_only_when_something_new_fails(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    rows = [_delivery(db, seed, n) for n in range(3)]
    [item] = _of(admin_client, "notifications.delivery")
    assert _decide(admin_client, "resolve", item).status_code == 200
    rows[2].status = "sent"  # one was sent again: less, not news
    db.commit()
    assert _of(admin_client, "notifications.delivery") == []
    later = _delivery(db, seed, 9, updated_at=utcnow() + timedelta(seconds=1))
    [again] = _of(admin_client, "notifications.delivery")
    assert again["detail"] == "3 повідомлення" and again["occurrence"] != item["occurrence"]
    # A page opened before the new failure does not decide about it.
    old = {"occurrence": item["occurrence"]}
    assert _decide(admin_client, "resolve", again, **old).status_code == 422
    later.updated_at = utcnow()
    db.commit()
    assert _decide(admin_client, "resolve", again).status_code == 200
    assert _of(admin_client, "notifications.delivery") == []


def test_telegram_request_until_it_is_closed(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    chat = make_chat(db, seed, kind="group", title="Група батьків", allow_requests=True)
    req = TgRequest(
        club_id=seed.club.id,
        chat_ref_id=chat.id,
        sender_name="Учасник",
        text="Питання",
        created_at=utcnow() - LONG_AGO,
    )
    fresh = TgRequest(club_id=seed.club.id, chat_ref_id=chat.id, sender_name="Новий", text="?")
    _put(db, req, fresh)
    [item] = _of(admin_client, "telegram_hub.unanswered")
    assert (item["key"], item["subject"], item["detail"]) == (req.id, "Учасник", "Група батьків")
    set_level(admin_client, seed, "telegram", "write")
    assert _of(coach_client, "telegram_hub.unanswered") == []  # may not post there
    req.status = "closed"
    db.commit()
    assert _of(admin_client, "telegram_hub.unanswered") == []


def test_telegram_failures_until_they_are_fixed(
    admin_client: TestClient, manager: TestClient, db: Session, seed: Seed
) -> None:
    chat = make_chat(db, seed, last_error=SECRET, can_post=False)
    post = TgPost(
        club_id=seed.club.id, chat_ref_id=chat.id, text="х", status="error", last_error=SECRET
    )
    _put(db, post)
    down = '{"ok": false, "error": "token=abc123", "permanent": true}'
    worker._set(db, worker.STATUS_KEY, down)
    db.commit()
    items = _of(admin_client, "telegram_hub.failure")
    assert {i["key"] for i in items} == {post.id, chat.id, "bot"}
    assert "token=" not in str(items)
    # The bot and the chats are settings: only the post is left for the others.
    assert [i["key"] for i in _of(manager, "telegram_hub.failure")] == [post.id]
    for item in items:
        assert admin_client.get(item["href"]).status_code == 200
    worker._set(db, worker.STATUS_KEY, '{"ok": true}')
    chat.last_error, post.status = None, "sent"
    db.commit()
    assert _of(admin_client, "telegram_hub.failure") == []
    post.status = "error"
    db.commit()
    assert len(_of(admin_client, "telegram_hub.failure")) == 1
    disable_module(admin_client, "notifications")  # the hub works through it
    assert _of(admin_client, "telegram_hub.failure") == []


# ---- the cloud -----------------------------------------------------------------------------


def test_cloud_until_it_works_again(
    admin_client: TestClient, manager: TestClient, db: Session, seed: Seed
) -> None:
    account = CloudAccount(club_id=seed.club.id, provider="google_drive", status="connected")
    _put(db, account)
    assert _of(admin_client, "cloud.failure") == []
    account.status, account.last_error = "reauth", "invalid_grant"
    copy = CloudObject(
        club_id=seed.club.id,
        storage_key=f"{seed.club.id}/athletes/x.jpg",
        area="athletes",
        status="error",
        last_error="weird_code_token=1",
    )
    _put(db, copy)
    items = {i["key"]: i for i in _of(admin_client, "cloud.failure")}
    assert set(items) == {account.id, "files"}
    assert "Підключіть хмару знову" in items[account.id]["detail"]
    assert items["files"]["detail"] == "1 файл" and "token=" not in str(items)
    assert admin_client.get(items["files"]["href"]).status_code == 200
    assert _of(manager, "cloud.failure") == []
    account.status, account.last_error, copy.status = "connected", None, "uploaded"
    db.commit()
    assert _of(admin_client, "cloud.failure") == []
    account.last_error, copy.status = "network", "queued"
    db.commit()
    assert _of(admin_client, "cloud.failure") == []  # the next run may put it right
    copy.updated_at = utcnow() - timedelta(hours=4)
    db.commit()
    assert [i["key"] for i in _of(admin_client, "cloud.failure")] == [account.id]


# ---- unanswered people ---------------------------------------------------------------------


def _cabinet(db: Session, seed: Seed, aid: str, age: timedelta, staff: bool = False) -> None:
    at = utcnow() - age
    values = {"club_id": seed.club.id, "athlete_id": aid, "from_staff": staff, "body": "Таємне"}
    _put(db, CabinetMessage(created_at=at, **values))


def test_cabinet_message_until_it_is_answered(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    mine = athlete(admin_client, "Свій", club(admin_client, "Мій", [seed.coach.id]))
    other = athlete(admin_client, "Чужий", club(admin_client, "Чужий"))
    for aid in (mine, other):
        _cabinet(db, seed, aid, timedelta(hours=100))
        _cabinet(db, seed, aid, timedelta(hours=95), staff=True)
        _cabinet(db, seed, aid, LONG_AGO)
        _cabinet(db, seed, aid, timedelta(hours=1))  # wrote again: still waits since then
    items = _of(admin_client, "messages.unanswered")
    assert {i["key"] for i in items} == {mine, other} and "Таємне" not in str(items)
    assert _of(coach_client, "messages.unanswered") == []
    set_level(admin_client, seed, "message", "read")
    [item] = _of(coach_client, "messages.unanswered")
    assert item["subject"] == "Свій Тест" and coach_client.get(item["href"]).status_code == 200
    # Reading is not answering.
    assert len(_of(coach_client, "messages.unanswered")) == 1
    # "Solved" (it was a thank-you) lasts until the next message.
    assert _decide(coach_client, "resolve", item).status_code == 200
    assert _of(coach_client, "messages.unanswered") == []
    _cabinet(db, seed, mine, timedelta(minutes=-1))  # after the decision
    assert len(_of(coach_client, "messages.unanswered")) == 1
    _cabinet(db, seed, mine, timedelta(minutes=-2), staff=True)
    assert _of(coach_client, "messages.unanswered") == []


def _trial(db: Session, seed: Seed, aid: str, age: timedelta) -> Trial:
    now: datetime = utcnow() - age
    trial = Trial(
        club_id=seed.club.id,
        athlete_id=aid,
        first_contact_on=now.date(),
        status="requested",
        created_at=now,
    )
    _put(db, trial)
    return trial


def test_trial_request_until_a_day_is_set(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    aid = athlete(admin_client, "Новачок", club(admin_client, "Дім"))
    trial = _trial(db, seed, aid, LONG_AGO)
    _trial(db, seed, athlete(admin_client, "Щойно", club(admin_client, "Дім 2")), RECENTLY)
    [item] = _of(admin_client, "trials.request")
    assert (item["key"], item["subject"]) == (trial.id, "Новачок Тест")
    assert admin_client.get(item["href"]).status_code == 200
    set_level(admin_client, seed, "trial", "read")
    assert _of(coach_client, "trials.request") == []  # another coach's club
    trial.status = "scheduled"
    db.commit()
    assert _of(admin_client, "trials.request") == []


def test_the_club_sets_how_long_a_request_may_wait(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    _trial(db, seed, athlete(admin_client, "Новачок", club(admin_client, "Дім")), RECENTLY)
    assert _of(admin_client, "trials.request") == []

    def put(value: object, by: TestClient = admin_client) -> int:
        body = {"key": "attention.request_hours", "value": value}
        return int(by.put("/api/v1/admin/options", json=body).status_code)

    assert put(48) in (200, 204)
    assert len(_of(admin_client, "trials.request")) == 1
    assert put(0) == 422 and put(100000) == 422
    assert put(24, coach_client) == 403
    assert "Звернення без відповіді" in admin_client.get("/admin/options").text


# ---- the installation ----------------------------------------------------------------------


def test_backups_until_one_succeeds(
    admin_client: TestClient,
    manager: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    health = SimpleNamespace(
        level="never", last_success_at=None, status={"error": SECRET}, note=None
    )
    archive: list[Any] = [None]
    monkeypatch.setattr(backup_source, "current_health", lambda: health)
    monkeypatch.setattr(backup_source, "current_success", lambda _h: archive[0])
    titles = {
        "never": "Резервної копії ще немає",
        "error": "Резервну копію не створено",
        "warn": "Давно не було резервної копії",
    }
    for level, title in titles.items():
        health.level = level
        [item] = _of(admin_client, "attention.backup")
        assert item["title"] == title and SECRET not in str(item)
        assert item["href"] == "/admin/backups"
    assert admin_client.get("/admin/backups").status_code == 200
    assert _of(manager, "attention.backup") == []
    # The backup is there, dated before older ones: the clock is named, not its age.
    health.note, archive[0] = "clock", Path("copy.zip")
    [item] = _of(admin_client, "attention.backup")
    assert item["title"].startswith("Дата останньої копії давніша")
    assert "дату й час на комп'ютері" in item["title"]
    # The database itself is damaged: said so, with what to do.
    health.level, health.note = "error", "damaged"
    [item] = _of(admin_client, "attention.backup")
    assert item["title"].startswith("Базу даних пошкоджено")
    assert "Не видаляйте їх" in item["detail"] and item["tone"] == "danger"
    health.note, archive[0] = None, None
    health.level, health.last_success_at = "ok", utcnow()
    [item] = _of(admin_client, "attention.backup")
    assert item["title"] == "Останню резервну копію не знайдено"
    archive[0] = Path("copy.zip")
    assert _of(admin_client, "attention.backup") == []
    lost = SimpleNamespace(last_error="gone")
    monkeypatch.setattr(mirror, "choice", lambda _club: lost)
    [item] = _of(admin_client, "attention.backup")
    assert item["title"] == "Додаткову копію не збережено"


def test_second_copy_until_it_has_the_newest_backups(
    admin_client: TestClient,
    manager: TestClient,
    settings: Settings,
    db: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No error is on record and yet the second place lacks the newest backups."""
    health = SimpleNamespace(level="ok", last_success_at=utcnow(), status={}, note=None)
    monkeypatch.setattr(backup_source, "current_health", lambda: health)
    monkeypatch.setattr(backup_source, "current_success", lambda _h: Path("copy.zip"))
    place = tmp_path / "usb"
    place.mkdir()
    r = admin_client.put("/api/v1/admin/storage-location", json={"mirror_dir": str(place)})
    assert r.status_code == 200, r.text
    mirror.wait()
    target = Path(r.json()["folder"]) / "backups"

    def local(name: str) -> None:
        (settings.backups_dir / name).write_bytes(b"zip")

    assert _of(admin_client, "attention.backup") == []  # no backups at all yet
    local("scm-backup-20261201-030000.zip")
    assert mirror.mirror(settings, backup.list_backups(settings)) == 1
    assert _of(admin_client, "attention.backup") == []
    # Half a day behind: a copy may still be on its way.
    local("scm-backup-20261201-150000.zip")
    assert _of(admin_client, "attention.backup") == []
    # Two nights without a copy, and nothing says that one failed.
    local("scm-backup-20261203-030000.zip")
    db.expire_all()
    assert mirror.choice(mirror.primary_club(db)).last_error is None
    [item] = _of(admin_client, "attention.backup")
    assert item["title"] == "У другій копії немає останніх резервних копій"
    assert item["href"] == "/setup/storage"
    assert admin_client.get(item["href"]).status_code == 200
    assert _of(manager, "attention.backup") == []
    # The copies are there: the item is gone, nobody had to close it.
    mirror.copy_all(settings)
    mirror.wait()
    assert len(list(target.iterdir())) == 3
    assert _of(admin_client, "attention.backup") == []
    # Somebody emptied the folder on the second disk.
    for copy in target.iterdir():
        copy.unlink()
    [item] = _of(admin_client, "attention.backup")
    assert item["title"] == "У другій копії немає останніх резервних копій"
    # A failed copy is said once, by the error.
    lost = SimpleNamespace(last_error="gone", folder=str(target.parent))
    monkeypatch.setattr(mirror, "choice", lambda _club: lost)
    [item] = _of(admin_client, "attention.backup")
    assert item["title"] == "Додаткову копію не збережено"


def test_disk_until_there_is_space(
    admin_client: TestClient,
    manager: TestClient,
    disk: FakeDisk,  # noqa: F811
) -> None:
    assert _of(admin_client, "storage_monitor.space") == []
    _low(disk, 10 * GB)
    [item] = _of(admin_client, "storage_monitor.space")
    assert item["tone"] == "warning" and "10" in item["detail"]
    assert _decide(admin_client, "resolve", item).status_code == 200
    assert _of(admin_client, "storage_monitor.space") == []
    _low(disk, GB // 100)  # worse: another matter
    [item] = _of(admin_client, "storage_monitor.space")
    assert item["tone"] == "danger" and admin_client.get(item["href"]).status_code == 200
    assert _of(manager, "storage_monitor.space") == []
    _low(disk, 60 * GB)
    assert _of(admin_client, "storage_monitor.space") == []


def test_another_club_of_the_installation_sees_none_of_it(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    aid = athlete(admin_client, "Наш", club(admin_client, "Дім"))
    _membership(admin_client, aid, _plan(admin_client, price="900"))
    _delivery(db, seed, 1)
    _cabinet(db, seed, aid, LONG_AGO)
    _trial(db, seed, aid, LONG_AGO)
    _message(db, _linked(db, seed, aid, "100"), LONG_AGO)
    own = {i["source"] for i in _all(admin_client)} - INSTALLATION
    assert own == {
        "membership.debt",
        "messages.unanswered",
        "notifications.delivery",
        "telegram_hub.unanswered",
        "trials.request",
    }
    elsewhere = Club(name="Elsewhere", slug="elsewhere")
    seed.admin.is_superadmin = False  # there is only one, and here it is the stranger
    _put(db, elsewhere)
    add_user(db, elsewhere, "stranger", ADMIN_PASSWORD, Role.ADMIN, superadmin=True)
    with TestClient(app) as stranger:
        web_login(stranger, "stranger", ADMIN_PASSWORD)
        assert {i["source"] for i in _all(stranger)} <= INSTALLATION
        item = {"source": "messages.unanswered", "key": aid}
        assert _decide(stranger, "resolve", item).status_code == 404


def test_attendance_only_coach_sees_none_of_it(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    aid = athlete(admin_client, "Свій", club(admin_client, "Мій", [seed.coach.id]))
    _cabinet(db, seed, aid, LONG_AGO)
    _trial(db, seed, aid, LONG_AGO)
    _message(db, _linked(db, seed, aid, "100"), LONG_AGO)
    _delivery(db, seed, 1)
    set_level(admin_client, seed, "attendance", "read")
    assert {i["source"] for i in _all(admin_client)} >= {
        "messages.unanswered",
        "trials.request",
        "telegram_hub.unanswered",
        "notifications.delivery",
    }
    assert _all(coach_client) == []
    assert db.scalar(select(func.count()).select_from(CabinetMessage)) == 1
