"""Notifications module: rule boundaries, recipients and visibility, dedup, dispatch with
retries over mocked channels (httpx.MockTransport, fake SMTP), Telegram linking, in-app
inbox, admin pages and the module toggle. No real network or mail server is used."""

from __future__ import annotations

import json
import logging
import smtplib
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.events.bus import bus
from app.core.models import AuditLog, Role
from app.modules.athletes.models import Athlete
from app.modules.notifications import delivery
from app.modules.notifications.channels import (
    EmailChannel,
    LogChannel,
    OutgoingMessage,
    TelegramChannel,
    escape_md,
)
from app.modules.notifications.events import NotificationSent
from app.modules.notifications.models import (
    Delivery,
    DeliveryStatus,
    Notification,
    NotificationPref,
    ReminderRule,
)
from app.modules.notifications.rules import birthday_on
from app.modules.notifications.settings import NotifySettings
from tests.api.conftest_b import athlete, club, disable_module, nav_hrefs, set_level
from tests.conftest import COACH_PASSWORD, Seed, add_user

TZ = ZoneInfo("Europe/Kyiv")
RULES = "/api/v1/notifications/rules"
DESTS = "/api/v1/notifications/destinations"
FAKE_TOKEN = "123:SECRET"  # not a real bot token; the Bot API is mocked


def _now(day: date, hhmm: str = "10:00") -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=TZ).astimezone(UTC)


def _live(**kw: Any) -> NotifySettings:
    """Settings of a production server (no dry run); secrets only from arguments."""
    values: dict[str, Any] = {"dry_run": False, "_env_file": None, **kw}
    return NotifySettings(**values)


def _set_birthday(db: Session, athlete_id: str, born: date) -> None:
    a = db.get(Athlete, athlete_id)
    assert a is not None
    a.birth_date = born
    db.commit()


def _rule(db: Session, seed: Seed, **kw: Any) -> ReminderRule:
    values: dict[str, Any] = {
        "club_id": seed.club.id,
        "name": "Rule",
        "kind": "birthday",
        "days_before": 0,
        "send_time": "09:00",
        "enabled": True,
        "destination_ids": [],
        "user_ids": [],
        "emails": [],
        **kw,
    }
    rule = ReminderRule(**values)
    db.add(rule)
    db.commit()
    return rule


def _deliveries(db: Session, **where: Any) -> list[Delivery]:
    db.expire_all()
    stmt = select(Delivery)
    for k, v in where.items():
        stmt = stmt.where(getattr(Delivery, k) == v)
    return list(db.scalars(stmt.order_by(Delivery.created_at)))


class FakeBot:
    """A Telegram Bot API stand-in behind ``httpx.MockTransport``."""

    def __init__(self, replies: list[tuple[int, dict[str, Any]]] | None = None) -> None:
        self.replies = replies or []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.updates: list[dict[str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        body = json.loads(request.content or b"{}")
        self.calls.append((method, body))
        if method == "getUpdates":
            offset = body.get("offset", 0)
            result = [u for u in self.updates if u["update_id"] >= offset]
            return httpx.Response(200, json={"ok": True, "result": result})
        if self.replies:
            status, payload = self.replies.pop(0)
            return httpx.Response(status, json=payload)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    def channel(self) -> TelegramChannel:
        client = httpx.Client(transport=httpx.MockTransport(self.handler))
        return TelegramChannel(FAKE_TOKEN, api_url="https://api.test", client=client)

    def sent(self) -> list[dict[str, Any]]:
        return [b for m, b in self.calls if m == "sendMessage"]


class FakeSMTP:
    instances: list[FakeSMTP] = []

    def __init__(self, fail: Exception | None = None) -> None:
        self.fail = fail
        self.logged_in: tuple[str, str] | None = None
        self.messages: list[Any] = []
        FakeSMTP.instances.append(self)

    def login(self, user: str, password: str) -> None:
        self.logged_in = (user, password)

    def send_message(self, msg: Any) -> None:
        if self.fail:
            raise self.fail
        self.messages.append(msg)

    def quit(self) -> None:
        pass


def _smtp(fail: Exception | None = None) -> Callable[[NotifySettings], FakeSMTP]:
    return lambda _s: FakeSMTP(fail)


# ---- rule boundaries -----------------------------------------------------------------------


def test_birthday_on_handles_feb_29() -> None:
    leapling = date(2008, 2, 29)
    assert birthday_on(leapling, date(2028, 2, 29))  # leap year: the real day
    assert not birthday_on(leapling, date(2028, 2, 28))
    assert birthday_on(leapling, date(2027, 2, 28))  # common year: Feb 28
    assert not birthday_on(leapling, date(2027, 3, 1))
    assert birthday_on(date(2000, 3, 1), date(2027, 3, 1))
    assert not birthday_on(date(2000, 3, 1), date(2027, 2, 28))


def test_birthday_today_and_n_days_before(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    day = date(2027, 6, 10)
    a = athlete(admin_client, "Іменинник", None)
    _set_birthday(db, a, date(2010, 6, 10))
    b = athlete(admin_client, "Завтрашній", None)
    _set_birthday(db, b, date(2011, 6, 13))
    today_rule = _rule(db, seed, name="today", user_ids=[seed.admin.id])
    ahead_rule = _rule(db, seed, name="ahead", days_before=3, user_ids=[seed.admin.id])

    assert delivery.daily_scan(db, "Europe/Kyiv", _now(day, "08:59")) == 0  # before send_time
    assert delivery.daily_scan(db, "Europe/Kyiv", _now(day, "09:00")) == 2
    rows = _deliveries(db)
    by_rule = {r.rule_id: r for r in rows}
    assert "Іменинник" in by_rule[today_rule.id].title
    assert "17" in by_rule[today_rule.id].body  # turns 17 today
    assert "Завтрашній" in by_rule[ahead_rule.id].title
    assert "через 3 дні" in by_rule[ahead_rule.id].body
    assert by_rule[today_rule.id].link == f"/athletes/{a}"
    # The scan runs every 15 minutes: the same reminder is never queued twice.
    assert delivery.daily_scan(db, "Europe/Kyiv", _now(day, "12:00")) == 0
    assert delivery.daily_scan(db, "Europe/Kyiv", _now(day + timedelta(days=1))) == 0
    assert len(_deliveries(db)) == 2


def test_feb_29_birthday_in_common_year(admin_client: TestClient, seed: Seed, db: Session) -> None:
    a = athlete(admin_client, "Високосний", None)
    _set_birthday(db, a, date(2012, 2, 29))
    _rule(db, seed, user_ids=[seed.admin.id])
    assert delivery.daily_scan(db, "Europe/Kyiv", _now(date(2027, 2, 27))) == 0
    assert delivery.daily_scan(db, "Europe/Kyiv", _now(date(2027, 2, 28))) == 1
    assert delivery.daily_scan(db, "Europe/Kyiv", _now(date(2027, 3, 1))) == 0


def test_medical_expiring_rule_and_disabled_source(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    from app.modules.medical.models import MedicalCertificate

    day = date(2027, 4, 1)
    a = athlete(admin_client, "Лікар", None)
    db.add(
        MedicalCertificate(
            club_id=seed.club.id,
            athlete_id=a,
            issued_on=day - timedelta(days=300),
            valid_until=day + timedelta(days=14),
        )
    )
    db.commit()
    _rule(db, seed, kind="medical_expiring", days_before=14, user_ids=[seed.admin.id])
    _rule(db, seed, kind="medical_expiring", days_before=13, user_ids=[seed.admin.id])
    disable_module(admin_client, "medical")
    assert delivery.daily_scan(db, "Europe/Kyiv", _now(day)) == 0  # source module off
    admin_client.put(
        "/api/v1/admin/modules", json={"module": "medical", "role": "*", "enabled": True}
    )
    assert delivery.daily_scan(db, "Europe/Kyiv", _now(day)) == 1  # only the 14-day rule
    assert "Лікар" in _deliveries(db)[0].title


def test_custom_rule_and_disabled_rule(seed: Seed, db: Session) -> None:
    day = date(2027, 9, 1)
    _rule(
        db,
        seed,
        kind="custom",
        days_before=2,
        custom_text="Збори батьків",
        custom_date=day + timedelta(days=2),
        emails=["parents@example.com"],
    )
    _rule(
        db,
        seed,
        kind="custom",
        enabled=False,
        custom_text="Off",
        custom_date=day,
        emails=["x@example.com"],
    )
    assert delivery.daily_scan(db, "Europe/Kyiv", _now(day)) == 1
    d = _deliveries(db)[0]
    assert (d.channel, d.recipient, d.title) == ("email", "parents@example.com", "Збори батьків")
    assert "03.09.2027" in d.body


# ---- recipients and visibility -----------------------------------------------------------


def test_recipients_respect_coach_visibility(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    set_level(admin_client, seed, "athlete.core", "read")
    mine = club(admin_client, "Моя філія", [seed.coach.id])
    foreign = club(admin_client, "Чужа філія", [])
    day = date(2027, 5, 5)
    for last, mc in (("Свій", mine), ("Чужий", foreign)):
        _set_birthday(db, athlete(admin_client, last, mc), date(2012, 5, 5))
    _rule(db, seed, user_ids=[seed.admin.id, seed.coach.id])

    assert delivery.daily_scan(db, "Europe/Kyiv", _now(day)) == 3
    coach_titles = [d.title for d in _deliveries(db, recipient_user_id=seed.coach.id)]
    admin_titles = sorted(d.title for d in _deliveries(db, recipient_user_id=seed.admin.id))
    assert len(coach_titles) == 1 and "Свій" in coach_titles[0]
    assert len(admin_titles) == 2


def test_user_preferences_choose_kinds_and_channels(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    r = coach_client.put(
        "/api/v1/notifications/preferences",
        json={"kinds": ["birthday"], "channels": ["in_app", "email"], "email": "Coach@Example.com"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["email"] == "coach@example.com"
    bad = coach_client.put("/api/v1/notifications/preferences", json={"channels": ["telegram"]})
    assert bad.status_code == 422  # Telegram is not linked yet
    audit = db.scalars(select(AuditLog).where(AuditLog.entity_type == "notification_pref")).all()
    assert [a.action for a in audit] == ["create"]

    set_level(admin_client, seed, "athlete.core", "read")
    mine = club(admin_client, "Філія", [seed.coach.id])
    day = date(2027, 7, 7)
    _set_birthday(db, athlete(admin_client, "Учень", mine), date(2015, 7, 7))
    _rule(db, seed, user_ids=[seed.coach.id])
    _rule(
        db, seed, kind="custom", custom_text="Не цікаво", custom_date=day, user_ids=[seed.coach.id]
    )
    delivery.daily_scan(db, "Europe/Kyiv", _now(day))
    got = sorted((d.kind, d.channel, d.recipient) for d in _deliveries(db))
    assert got == [
        ("birthday", "email", "coach@example.com"),
        ("birthday", "in_app", seed.coach.id),
    ]  # the custom kind is switched off by the coach


# ---- rules API: admin and coach ----------------------------------------------------------


def test_coach_rules_are_limited_to_own_clubs_and_recipients(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    set_level(admin_client, seed, "athlete.core", "read")
    mine = club(admin_client, "Моя", [seed.coach.id])
    foreign = club(admin_client, "Чужа", [])
    my_chat = admin_client.post(
        DESTS,
        json={
            "name": "Група Моя",
            "kind": "telegram",
            "address": "-100123",
            "member_club_id": mine,
        },
    ).json()["id"]
    club_chat = admin_client.post(
        DESTS, json={"name": "Канал клубу", "kind": "telegram", "address": "@scm_club"}
    ).json()["id"]
    body = {"name": "ДН", "kind": "birthday", "member_club_id": mine, "destination_ids": [my_chat]}

    assert coach_client.get(RULES).status_code == 403
    assert coach_client.post(RULES, json=body).status_code == 403
    set_level(admin_client, seed, "notification", "write")

    assert coach_client.post(RULES, json={**body, "member_club_id": None}).status_code == 422
    assert coach_client.post(RULES, json={**body, "member_club_id": foreign}).status_code == 422
    r = coach_client.post(RULES, json={**body, "destination_ids": [club_chat]})
    assert r.status_code == 422 and "destination_ids" in r.text
    r = coach_client.post(RULES, json=body)
    assert r.status_code == 201, r.text
    rule_id = r.json()["id"]

    admin_rule = admin_client.post(
        RULES, json={"name": "Усі", "kind": "birthday", "emails": ["a@example.com"]}
    ).json()
    assert [x["id"] for x in coach_client.get(RULES).json()] == [rule_id]  # own clubs only
    assert coach_client.get(f"{RULES}/{admin_rule['id']}").status_code == 404
    assert coach_client.patch(f"{RULES}/{rule_id}", json={"days_before": 2}).status_code == 200
    assert coach_client.delete(f"{RULES}/{rule_id}").status_code == 403  # admin only
    assert admin_client.delete(f"{RULES}/{rule_id}").status_code == 204
    assert admin_client.post(f"{RULES}/{rule_id}/restore").status_code == 200
    audit = db.scalars(select(AuditLog).where(AuditLog.entity_type == "reminder_rule")).all()
    assert {a.action for a in audit} >= {"create", "update", "delete", "restore"}


def test_permission_matrix_limits_rule_kinds_and_recipients(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    from app.modules.medical.models import MedicalCertificate

    set_level(admin_client, seed, "athlete.core", "read")
    mine = club(admin_client, "Моя", [seed.coach.id])
    set_level(admin_client, seed, "notification", "write")
    set_level(admin_client, seed, "medical", "none")
    body = {"name": "Довідки", "kind": "medical_expiring", "member_club_id": mine}
    r = coach_client.post(RULES, json={**body, "user_ids": [seed.coach.id]})
    assert r.status_code == 422 and "kind" in r.text

    day = date(2027, 4, 1)
    a = athlete(admin_client, "Лікар", mine)
    db.add(
        MedicalCertificate(
            club_id=seed.club.id, athlete_id=a, issued_on=day, valid_until=day + timedelta(days=7)
        )
    )
    db.commit()
    _rule(db, seed, kind="medical_expiring", days_before=7, user_ids=[seed.admin.id, seed.coach.id])
    assert delivery.daily_scan(db, "Europe/Kyiv", _now(day)) == 1
    assert _deliveries(db, recipient_user_id=seed.coach.id) == []

    set_level(admin_client, seed, "medical", "read")
    assert coach_client.post(RULES, json={**body, "user_ids": [seed.coach.id]}).status_code == 201


def test_rule_stops_when_its_coach_author_loses_access(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "notification", "write")
    mine = club(admin_client, "Моя", [seed.coach.id])
    chat = admin_client.post(
        DESTS,
        json={"name": "Група", "kind": "telegram", "address": "-100123", "member_club_id": mine},
    ).json()["id"]
    body = {"name": "ДН", "kind": "birthday", "member_club_id": mine, "destination_ids": [chat]}
    assert coach_client.post(RULES, json=body).status_code == 201
    admin_client.post(RULES, json={"name": "Усі", "kind": "birthday", "emails": ["a@example.com"]})
    day = date(2027, 5, 10)
    _set_birthday(db, athlete(admin_client, "Іменинник", mine), date(2015, 5, 10))

    assert delivery.daily_scan(db, "Europe/Kyiv", _now(day)) == 2  # group chat + e-mail
    queued = _deliveries(db, channel="telegram")
    assert [d.status for d in queued] == ["queued"]

    set_level(admin_client, seed, "notification", "none")  # revoked after queueing
    stats = delivery.dispatch(db, NotifySettings(_env_file=None), "dev")
    assert stats == {"sent": 1, "failed": 0, "cancelled": 1}  # the admin rule still works
    d = _deliveries(db, channel="telegram")[0]
    assert (d.status, d.last_error, d.next_attempt_at) == ("cancelled", "Access revoked", None)
    assert delivery.daily_scan(db, "Europe/Kyiv", _now(date(2028, 5, 10))) == 1

    set_level(admin_client, seed, "notification", "write")
    from app.modules.athletes.models import member_club_coach

    db.execute(member_club_coach.delete().where(member_club_coach.c.member_club_id == mine))
    db.commit()
    rule = db.scalar(select(ReminderRule).where(ReminderRule.name == "ДН"))
    assert rule is not None and not delivery.rule_owner_ok(db, rule)


def test_topbar_bell_shows_unread_count_and_hides_with_module(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    html = admin_client.get("/").text
    assert 'data-topbar="/notifications"' in html and "Сповіщення (" not in html
    for key in ("a", "b"):
        delivery.queue(
            db,
            club_id=seed.club.id,
            kind="custom",
            recipient=delivery.Recipient(
                "in_app", seed.admin.id, user_id=seed.admin.id, role=Role.ADMIN
            ),
            rendered=delivery.render("custom", text=key, on=date(2027, 1, 1), days=0),
            key=key,
        )
    db.commit()
    delivery.dispatch(db, NotifySettings(_env_file=None), "dev")
    assert 'aria-label="Сповіщення (2)"' in admin_client.get("/").text

    disable_module(admin_client, "notifications")
    assert 'data-topbar="/notifications"' not in admin_client.get("/").text


def test_rule_validation(admin_client: TestClient) -> None:
    r = admin_client.post(
        RULES,
        json={
            "name": "",
            "kind": "nope",
            "days_before": 400,
            "send_time": "25:00",
            "emails": ["x"],
        },
    )
    assert r.status_code == 422
    for field in ("name", "kind", "days_before", "send_time", "emails"):
        assert field in r.text
    r = admin_client.post(RULES, json={"name": "Без адресатів", "kind": "birthday"})
    assert r.status_code == 422 and "recipients" in r.text
    r = admin_client.post(
        RULES, json={"name": "Своє", "kind": "custom", "emails": ["a@example.com"]}
    )
    assert r.status_code == 422 and "custom_date" in r.text


# ---- channels -----------------------------------------------------------------------------


def _msg(**kw: Any) -> OutgoingMessage:
    values: dict[str, Any] = {
        "delivery_id": "D1",
        "club_id": "C1",
        "kind": "birthday",
        "to": "-100500",
        "title": "Іван (Junior) 1.0!",
        "body": "Виповнюється 10_",
        "link": "https://club.example/athletes/1",
    }
    values.update(kw)
    return OutgoingMessage(**values)


def test_telegram_markdown_escaping_and_errors_hide_token() -> None:
    assert escape_md("a_b*c[d](e)~`>#+-=|{}.!\\") == (
        "a\\_b\\*c\\[d\\]\\(e\\)\\~\\`\\>\\#\\+\\-\\=\\|\\{\\}\\.\\!\\\\"
    )
    bot = FakeBot([(403, {"ok": False, "description": "Forbidden: bot was blocked; 123:SECRET"})])
    ch = bot.channel()
    res = ch.send(_msg())
    assert not res.ok and not res.retry
    assert "SECRET" not in (res.error or "")
    assert ch.send(_msg()).ok
    sent = bot.sent()[-1]
    assert sent["parse_mode"] == "MarkdownV2" and sent["chat_id"] == "-100500"
    assert sent["text"].startswith("*Іван \\(Junior\\) 1\\.0\\!*\nВиповнюється 10\\_")
    assert "[Open](https://club.example/athletes/1)" in sent["text"]

    def boom(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("https://api.test/bot123:SECRET/sendMessage")

    broken = TelegramChannel(
        "123:SECRET",
        api_url="https://api.test",
        client=httpx.Client(transport=httpx.MockTransport(boom)),
    )
    res = broken.send(_msg())
    assert not res.ok and res.retry and "SECRET" not in (res.error or "")


def test_channels_not_configured_fail_with_reason() -> None:
    res = TelegramChannel(None).send(_msg())
    assert not res.ok and "not configured" in (res.error or "")
    res = EmailChannel(_live()).send(_msg(to="a@example.com"))
    assert not res.ok and "SMTP is not configured" in (res.error or "")


def test_email_channel_with_fake_smtp() -> None:
    FakeSMTP.instances.clear()
    s = _live(smtp_host="smtp.test", smtp_from="club@example.com", smtp_user="u", smtp_password="p")
    res = EmailChannel(s, _smtp()).send(_msg(to="parent@example.com"))
    assert res.ok
    smtp = FakeSMTP.instances[-1]
    assert smtp.logged_in == ("u", "p")
    mail = smtp.messages[0]
    assert mail["To"] == "parent@example.com" and mail["From"] == "club@example.com"
    assert "https://club.example/athletes/1" in mail.get_content()

    refused = smtplib.SMTPRecipientsRefused({"x@example.com": (550, b"no")})
    res = EmailChannel(s, _smtp(refused)).send(_msg(to="x@example.com"))
    assert not res.ok and not res.retry
    res = EmailChannel(s, _smtp(OSError("down"))).send(_msg(to="x@example.com"))
    assert not res.ok and res.retry and "unreachable" in (res.error or "")


def test_log_channel_writes_no_personal_data(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="scm.notifications"):
        assert LogChannel("telegram").send(_msg()).ok
    assert "D1" in caplog.text
    assert "Іван" not in caplog.text and "-100500" not in caplog.text


# ---- dispatch: retry, backoff, dedup, events ----------------------------------------------


def _queue_telegram(db: Session, seed: Seed, key: str = "k1") -> Delivery:
    d = delivery.queue(
        db,
        club_id=seed.club.id,
        kind="custom",
        recipient=delivery.Recipient("telegram", "-100777", broadcast=True),
        rendered=delivery.render("custom", text="Тренування", on=date(2027, 1, 1), days=0),
        key=key,
    )
    db.commit()
    assert d is not None
    return d


def test_dispatch_retries_with_backoff_until_max_attempts(seed: Seed, db: Session) -> None:
    d = _queue_telegram(db, seed)
    assert (
        delivery.queue(  # same dedup key: not queued again
            db,
            club_id=seed.club.id,
            kind="custom",
            recipient=delivery.Recipient("telegram", "-100777", broadcast=True),
            rendered=delivery.render("custom", text="x", on=date(2027, 1, 1), days=0),
            key="k1",
        )
        is None
    )
    bot = FakeBot([(429, {"ok": False, "description": "Too Many Requests"})] * 3)
    s = _live(telegram_bot_token="123:SECRET", max_attempts=3)
    chans = {"telegram": bot.channel()}
    t0 = datetime(2027, 1, 1, 8, 0, tzinfo=UTC)

    assert delivery.dispatch(db, s, "prod", channels=chans, now=t0) == {
        "sent": 0,
        "failed": 1,
        "cancelled": 0,
    }
    db.refresh(d)
    assert (d.status, d.attempts) == ("failed", 1)
    assert d.next_attempt_at is not None
    assert delivery.dispatch(db, s, "prod", channels=chans, now=t0) == {
        "sent": 0,
        "failed": 0,
        "cancelled": 0,
    }
    t1 = t0 + timedelta(minutes=1)
    delivery.dispatch(db, s, "prod", channels=chans, now=t1)
    delivery.dispatch(db, s, "prod", channels=chans, now=t1 + timedelta(minutes=5))
    db.refresh(d)
    assert (d.status, d.attempts, d.next_attempt_at) == ("failed", 3, None)  # gave up
    assert "429" in (d.last_error or "")
    assert delivery.dispatch(db, s, "prod", channels=chans, now=t1 + timedelta(days=1)) == {
        "sent": 0,
        "failed": 0,
        "cancelled": 0,
    }
    assert len(bot.sent()) == 3


def test_dispatch_success_publishes_event_and_admin_retry(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    seen: list[NotificationSent] = []
    bus.subscribe(NotificationSent, seen.append)
    d = _queue_telegram(db, seed)
    bot = FakeBot([(500, {"ok": False, "description": "Internal"})])
    s = _live(telegram_bot_token="123:SECRET", public_url="https://club.example")
    delivery.dispatch(db, s, "prod", channels={"telegram": bot.channel()})
    db.refresh(d)
    assert d.status == "failed"
    r = admin_client.post(f"/api/v1/notifications/deliveries/{d.id}/retry")
    assert r.status_code == 200 and r.json()["status"] == "queued"
    delivery.dispatch(db, s, "prod", channels={"telegram": bot.channel()})
    db.refresh(d)
    assert (d.status, d.attempts) == ("sent", 1)
    assert d.sent_at is not None and d.last_error is None
    assert [e.delivery_id for e in seen] == [d.id]
    log = admin_client.get("/api/v1/notifications/deliveries?status=sent").json()
    assert [x["id"] for x in log] == [d.id]


def test_dispatch_not_configured_fails_without_exception(seed: Seed, db: Session) -> None:
    d = _queue_telegram(db, seed)
    stats = delivery.dispatch(db, _live(), "prod")  # real channels, nothing configured
    db.refresh(d)
    assert stats == {"sent": 0, "failed": 1, "cancelled": 0}
    assert d.status == "failed" and "not configured" in (d.last_error or "")


def test_dry_run_in_dev_and_in_app_inbox(admin_client: TestClient, seed: Seed, db: Session) -> None:
    _queue_telegram(db, seed)
    delivery.queue(
        db,
        club_id=seed.club.id,
        kind="birthday",
        recipient=delivery.Recipient(
            "in_app", seed.admin.id, user_id=seed.admin.id, role=Role.ADMIN
        ),
        rendered=delivery.render("birthday", name="Олена", age=12, days=0, on=date(2027, 1, 1)),
        key="inapp",
        path="/athletes/x",
    )
    db.commit()
    stats = delivery.dispatch(db, NotifySettings(_env_file=None), "dev")  # dry run in dev
    assert stats == {"sent": 2, "failed": 0, "cancelled": 0}
    assert {d.status for d in _deliveries(db)} == {DeliveryStatus.SENT.value}

    assert admin_client.get("/api/v1/notifications/unread-count").json() == {"count": 1}
    items = admin_client.get("/api/v1/notifications").json()
    assert "Олена" in items[0]["title"] and items[0]["link"] == "/athletes/x"
    page = admin_client.get("/notifications")
    assert page.status_code == 200 and "Олена" in page.text
    r = admin_client.post(f"/notifications/{items[0]['id']}/read", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/athletes/x"
    assert admin_client.get("/api/v1/notifications/unread-count").json() == {"count": 0}
    # Another user's notification is not reachable.
    other = Notification(club_id=seed.club.id, user_id=seed.coach.id, kind="custom", title="X")
    db.add(other)
    db.commit()
    assert admin_client.post(f"/api/v1/notifications/{other.id}/read").status_code == 404
    assert admin_client.post("/api/v1/notifications/read-all").json() == {"count": 0}


# ---- Telegram linking -------------------------------------------------------------------


def test_telegram_link_by_code_and_unlink(
    coach_client: TestClient, seed: Seed, db: Session
) -> None:
    r = coach_client.post(
        "/api/v1/notifications/telegram/link", json={"current_password": COACH_PASSWORD}
    )
    assert r.status_code == 200
    code = r.json()["code"]
    assert r.json()["command"] == f"/start {code}"
    bot = FakeBot()
    bot.updates = [
        {"update_id": 10, "message": {"chat": {"id": 555}, "text": "/start WRONG"}},
        {
            "update_id": 11,
            "message": {"chat": {"id": 777, "type": "private"}, "text": f"/start {code}"},
        },
        {"update_id": 12, "message": {"chat": {"id": -100}, "text": "/chatid@scm_bot"}},
    ]
    s = _live(telegram_bot_token="123:SECRET")
    assert delivery.telegram_poll(db, s, bot.channel()) == 1
    replies = {b["chat_id"]: b["text"] for b in bot.sent()}
    assert "недійсний" in replies[555] and "Готово" in replies[777] and "-100" in replies[-100]
    pref = db.scalars(
        select(NotificationPref).where(NotificationPref.user_id == seed.coach.id)
    ).one()
    assert pref.telegram_chat_id == "777" and pref.link_code is None
    assert "telegram" in pref.channels
    # The offset moves on: the same updates are not processed twice.
    assert delivery.telegram_poll(db, s, bot.channel()) == 0
    assert bot.calls[-1][1]["offset"] == 13
    assert coach_client.get("/me/notifications").status_code == 200

    r = coach_client.delete("/api/v1/notifications/telegram/link")
    assert r.json()["telegram_linked"] is False and "telegram" not in r.json()["channels"]
    audit = db.scalars(select(AuditLog).where(AuditLog.entity_type == "notification_pref")).all()
    assert all("telegram_chat_id" not in (a.changes or {}) for a in audit)  # never audited


def test_expired_link_code_is_rejected(coach_client: TestClient, seed: Seed, db: Session) -> None:
    code = coach_client.post(
        "/api/v1/notifications/telegram/link", json={"current_password": COACH_PASSWORD}
    ).json()["code"]
    bot = FakeBot()
    bot.updates = [
        {
            "update_id": 1,
            "message": {"chat": {"id": 9, "type": "private"}, "text": f"/start {code}"},
        }
    ]
    later = utcnow() + timedelta(minutes=16)
    assert (
        delivery.telegram_poll(db, _live(telegram_bot_token="1:x"), bot.channel(), now=later) == 0
    )


def test_link_code_works_only_in_a_private_chat(
    coach_client: TestClient, seed: Seed, db: Session
) -> None:
    """A group would get the person's messages and reset links; the code it saw dies."""
    code = coach_client.post(
        "/api/v1/notifications/telegram/link", json={"current_password": COACH_PASSWORD}
    ).json()["code"]
    bot = FakeBot()
    group = {"id": -100777, "type": "supergroup", "title": "Club"}
    bot.updates = [{"update_id": 1, "message": {"chat": group, "text": f"/start@scm_bot {code}"}}]
    s = _live(telegram_bot_token="1:x")
    assert delivery.telegram_poll(db, s, bot.channel()) == 0
    assert "особистому" in bot.sent()[-1]["text"]
    pref = db.scalars(
        select(NotificationPref).where(NotificationPref.user_id == seed.coach.id)
    ).one()
    db.refresh(pref)
    assert pref.telegram_chat_id is None and pref.link_code is None
    # The code seen by the group does not work in a private chat either.
    private = {"id": 4242, "type": "private"}
    bot.updates = [{"update_id": 2, "message": {"chat": private, "text": f"/start {code}"}}]
    assert delivery.telegram_poll(db, s, bot.channel()) == 0
    db.refresh(pref)
    assert pref.telegram_chat_id is None


# ---- admin pages, destinations, events, module toggle -------------------------------------


def test_admin_destinations_and_test_message(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    assert admin_client.get("/admin/notifications").status_code == 200
    bad = admin_client.post(DESTS, json={"name": "X", "kind": "telegram", "address": "chat"})
    assert bad.status_code == 422 and "address" in bad.text
    d = admin_client.post(
        DESTS, json={"name": "Пошта", "kind": "email", "address": "Club@Example.com"}
    )
    assert d.status_code == 201 and d.json()["address"] == "club@example.com"
    dest = d.json()["id"]
    assert coach_client.get(DESTS).status_code == 403
    assert coach_client.post(f"{DESTS}/{dest}/test").status_code == 403
    r = admin_client.post(f"/admin/notifications/destinations/{dest}/test", follow_redirects=False)
    assert r.status_code == 303
    rows = _deliveries(db, kind="test")
    assert len(rows) == 1 and rows[0].status == "queued"  # queued, never sent in the request
    assert rows[0].recipient == "club@example.com"
    page = admin_client.get("/admin/notifications")
    assert "Пошта" in page.text and "club@example.com" in page.text
    status = admin_client.get("/api/v1/notifications/status").json()
    assert status["telegram_configured"] is False and status["dry_run"] is True
    assert status["deliveries"] == {"queued": 1}


def test_result_added_queues_congratulations(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    from app.modules.competitions.models import Result
    from app.modules.competitions.service import ResultAdded

    a = athlete(admin_client, "Чемпіон", None)
    _rule(db, seed, kind="result_added", emails=["coach@example.com"])
    for place in (1, 0):
        res = Result(
            club_id=seed.club.id,
            athlete_id=a,
            event_name="Кубок міста",
            event_date=date(2027, 3, 3),
            place=place,
        )
        db.add(res)
        db.flush()
        bus.publish(
            db,
            ResultAdded(
                club_id=seed.club.id,
                athlete_id=a,
                result_id=res.id,
                tournament_id=None,
                event_date="2027-03-03",
                place=place,
            ),
        )
        db.commit()
    rows = _deliveries(db, kind="result_added")
    assert len(rows) == 1  # only the medal
    assert "Чемпіон" in rows[0].title and "1 місце" in rows[0].body


def test_web_pages_render(admin_client: TestClient, seed: Seed, db: Session) -> None:
    _rule(db, seed, name="Видиме правило", emails=["a@example.com"])
    for url in (
        "/notifications",
        "/notifications/rules",
        "/notifications/rules/new",
        "/me/notifications",
    ):
        r = admin_client.get(url)
        assert r.status_code == 200, url
    assert "Видиме правило" in admin_client.get("/notifications/rules").text
    r = admin_client.post(
        "/notifications/rules/new",
        data={
            "name": "Веб",
            "kind": "birthday",
            "send_time": "08:30",
            "days_before": "1",
            "enabled": "true",
            "emails": "a@example.com\nb@example.com",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    rule = db.scalars(select(ReminderRule).where(ReminderRule.name == "Веб")).one()
    assert rule.emails == ["a@example.com", "b@example.com"] and rule.send_time == "08:30"
    assert admin_client.get(f"/notifications/rules/{rule.id}").status_code == 200
    r = admin_client.post("/notifications/rules/new", data={"name": ""})
    assert r.status_code == 422
    r = admin_client.post("/notifications/rules/new", data={"name": "Без адресатів"})
    assert r.status_code == 422
    assert 'id="recipients-error"' in r.text
    assert 'id="f-destination_ids" tabindex="-1" aria-describedby="recipients-error"' in r.text
    r = admin_client.post(
        "/me/notifications",
        data={"kinds": ["birthday"], "channels": ["in_app"]},
        follow_redirects=False,
    )
    assert r.status_code == 303
    dash = nav_hrefs(admin_client)
    assert 'href="/notifications"' in dash and "Нагадування на 7 днів" in dash


def test_module_disabled_hides_routes_nav_and_stops_scan(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    assert 'href="/notifications"' in nav_hrefs(coach_client)
    _rule(
        db,
        seed,
        kind="custom",
        custom_text="x",
        custom_date=date(2027, 1, 1),
        emails=["a@example.com"],
    )
    disable_module(admin_client, "notifications")
    for url in (
        "/notifications",
        "/me/notifications",
        "/admin/notifications",
        "/api/v1/notifications",
    ):
        assert admin_client.get(url).status_code == 404, url
    assert 'href="/notifications"' not in nav_hrefs(coach_client)
    me = admin_client.get("/me").text
    assert 'href="/me/notifications"' not in me  # the profile tab is gone too
    assert delivery.daily_scan(db, "Europe/Kyiv", _now(date(2027, 1, 1))) == 0
    _queue_telegram(db, seed)
    assert delivery.dispatch(db, NotifySettings(_env_file=None), "dev") == {
        "sent": 0,
        "failed": 0,
        "cancelled": 0,
    }


def test_coach_cannot_add_inaccessible_user_and_sees_own_inbox_only(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    from app.core.models import Club

    other_club = Club(name="Інший клуб", slug="other")
    db.add(other_club)
    db.commit()
    stranger = add_user(db, other_club, "stranger", "Stranger-Pass-2026!", Role.COACH)
    mine = club(admin_client, "Моя", [seed.coach.id])
    set_level(admin_client, seed, "notification", "write")
    r = coach_client.post(
        RULES,
        json={"name": "x", "kind": "birthday", "member_club_id": mine, "user_ids": [stranger.id]},
    )
    assert r.status_code == 422 and "user_ids" in r.text
    assert coach_client.get("/api/v1/notifications").json() == []


def test_seed_creates_rules_for_admins(db: Session, seed: Seed) -> None:
    from app.core.audit.service import bind_actor
    from app.core.context import Actor, ClubContext
    from app.modules.notifications.seed import seed as notifications_seed

    admin = Actor(seed.admin.id, "seed", seed.club.id, Role.ADMIN)
    bind_actor(db, admin)
    ctx = ClubContext(club_id=seed.club.id, actor=admin)
    notifications_seed(db, ctx, 10)
    db.commit()
    rules = db.scalars(select(ReminderRule)).all()
    assert len(rules) == 5 and all(r.user_ids == [seed.admin.id] for r in rules)
    notifications_seed(db, ctx, 10)  # idempotent
    db.commit()
    assert len(db.scalars(select(ReminderRule)).all()) == 5


def test_inbox_unread_badge_and_empty_states(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    empty = admin_client.get("/notifications?unread=1").text
    assert "data-empty-reset" in empty and 'href="/notifications"' in empty
    db.add(Notification(club_id=seed.club.id, user_id=seed.admin.id, kind="custom", title="Y"))
    db.commit()
    page = admin_client.get("/notifications").text
    assert "data-unread-badge" in page and "Нове" in page  # not by colour alone


def test_rules_empty_state_offers_first_rule_to_writers_only(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    page = admin_client.get("/notifications/rules").text
    assert "data-empty-actions" in page and 'href="/notifications/rules/new"' in page
    set_level(admin_client, seed, "notification", "read")
    assert "data-empty-actions" not in coach_client.get("/notifications/rules").text
