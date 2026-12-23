"""Reminders for the personal cabinets (B25): the page, who is told about what, the
events, consent, quiet hours, the daily cap, and what stays closed. Real ``Delivery``
rows are asserted: who, channel, link and text. Telegram and mail are stand-ins: nothing
leaves the test."""

from __future__ import annotations

import re
import time as clock
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select, update
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.i18n import get_translator
from app.core.models import Role, User, UserClub
from app.modules.athletes.models import Athlete
from app.modules.notifications import cabinet, cabinet_router, delivery
from app.modules.notifications import telegram as telegram_updates
from app.modules.notifications.channels import EmailChannel, InAppChannel, LogChannel
from app.modules.notifications.models import Delivery, NotificationPref, ReminderRule
from app.modules.notifications.settings import NotifySettings
from app.modules.notifications.telegram import TelegramUpdate
from app.modules.portal.models import PortalLink
from tests.api.conftest_b import club, disable_module
from tests.api.test_groups import _group, _members, _slot
from tests.api.test_notifications import FAKE_TOKEN, FakeBot, FakeSMTP, _smtp
from tests.api.test_portal import PASSWORD, _athlete, _born, _invite, _join, _link
from tests.conftest import Seed, club_day

TZ = ZoneInfo("Europe/Kyiv")
TODAY = club_day()


def _now(hhmm: str = "10:00", day: date = TODAY) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=TZ).astimezone(UTC)


def _settings(**kw: Any) -> NotifySettings:
    return NotifySettings(_env_file=None, **kw)  # type: ignore[call-arg]


def _user(db: Session, username: str) -> User:
    user = db.scalar(select(User).where(User.username == username))
    assert user is not None
    return user


def _first(db: Session, athlete_id: str, name: str) -> None:
    db.execute(update(Athlete).where(Athlete.id == athlete_id).values(first_name=name))
    db.commit()


def _family(app: FastAPI, admin: TestClient, db: Session) -> tuple[TestClient, str, str, User]:
    """A parent of two children (Оля, Петро)."""
    first = _athlete(admin, "Перша", _born(10))
    second = _athlete(admin, "Другий", _born(12))
    _first(db, first, "Оля")
    _first(db, second, "Петро")
    parent = _join(app, _invite(admin, first, "parent")["url"], "parent1")
    user = _user(db, "parent1")
    _link(admin, second, user_id=user.id, relation="parent")
    return parent, first, second, user


def _other_family(app: FastAPI, admin: TestClient, db: Session) -> tuple[TestClient, str, User]:
    kid = _athlete(admin, "Чужий", _born(9))
    _first(db, kid, "Чужинець")
    other = _join(app, _invite(admin, kid, "parent")["url"], "parent2")
    return other, kid, _user(db, "parent2")


def _plan(admin: TestClient) -> str:
    r = admin.post(
        "/api/v1/membership/plans", json={"name": "Місячний", "price": "1200", "duration_months": 1}
    )
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _membership(admin: TestClient, plan: str, athlete_id: str, start: date, end: date) -> None:
    r = admin.post(
        "/api/v1/membership",
        json={
            "athlete_id": athlete_id,
            "plan_id": plan,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        },
    )
    assert r.status_code == 201, r.text


def _rule(db: Session, seed: Seed, **kw: Any) -> ReminderRule:
    values: dict[str, Any] = {
        "club_id": seed.club.id,
        "name": "Rule",
        "kind": "membership_expiring",
        "days_before": 3,
        "send_time": "09:00",
        "enabled": True,
        "destination_ids": [],
        "user_ids": [],
        "emails": [],
        "to_cabinets": True,
        **kw,
    }
    rule = ReminderRule(**values)
    db.add(rule)
    db.commit()
    return rule


def _scan(db: Session, **kw: Any) -> int:
    return delivery.daily_scan(db, "Europe/Kyiv", _now(), settings=_settings(**kw))


def _mine(db: Session, user: User, **where: Any) -> list[Delivery]:
    db.expire_all()
    stmt = select(Delivery).where(Delivery.recipient_user_id == user.id)
    for k, v in where.items():
        stmt = stmt.where(getattr(Delivery, k) == v)
    return list(db.scalars(stmt.order_by(Delivery.created_at, Delivery.id)))


def _all(db: Session) -> list[Delivery]:
    db.expire_all()
    return list(db.scalars(select(Delivery)))


class _Bot:
    """Stands in for the Telegram channel inside a bot update."""

    def __init__(self) -> None:
        self.said: list[tuple[int, str]] = []

    def send_plain(self, chat_id: int, text: str) -> None:
        self.said.append((chat_id, text))


def _bot_says(db: Session, chat_id: int, text: str) -> _Bot:
    bot = _Bot()
    upd = TelegramUpdate(
        db,
        {"update_id": 1, "message": {"chat": {"id": chat_id, "type": "private"}, "text": text}},
        bot,  # type: ignore[arg-type]
        utcnow(),
        get_translator("uk"),
    )
    delivery._handle_update(upd)
    return bot


def _link_telegram(db: Session, c: TestClient, chat_id: int) -> None:
    code = c.post(
        "/api/v1/my/notifications/telegram/link", json={"current_password": PASSWORD}
    ).json()["code"]
    _bot_says(db, chat_id, f"/start {code}")


def _choose(c: TestClient, *channels: str, expect: int = 200, **kw: Any) -> Any:
    r = c.put("/api/v1/my/notifications/settings", json={"channels": list(channels), **kw})
    assert r.status_code == expect, r.text
    return r.json()


def _set_email(db: Session, user: User, email: str) -> None:
    db.execute(update(User).where(User.id == user.id).values(email=email))
    db.commit()


# ---- T1: the page --------------------------------------------------------------------------


def test_t1_page_for_cabinets_and_staff_goes_to_its_own(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    parent, *_ = _family(app, admin_client, db)
    assert 'href="/my/notifications"' in parent.get("/my").text
    page = parent.get("/my/notifications")
    assert page.status_code == 200 and "data-my-settings" in page.text
    assert parent.get("/api/v1/my/notifications").json() == []
    s = parent.get("/api/v1/my/notifications/settings").json()
    assert s["channels"] == ["in_app"] and set(s["kinds"]) == set(cabinet.KINDS)
    # The staff: its own page; the cabinet's API does not exist for it.
    r = admin_client.get("/my/notifications", follow_redirects=False)
    assert r.status_code in (302, 303) and r.headers["location"] == "/me/notifications"
    assert admin_client.get("/api/v1/my/notifications").status_code == 404
    # The staff's own settings and inbox stay closed to the cabinet.
    assert parent.get("/me/notifications").status_code in (403, 404)
    assert parent.get("/api/v1/notifications").status_code in (403, 404)


# ---- T2, T4, T5: rule-driven, consent, one per child ---------------------------------------


def test_t2_t4_t5_membership_expiring(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    parent, first, second, user = _family(app, admin_client, db)
    _other, kid, stranger = _other_family(app, admin_client, db)
    plan = _plan(admin_client)
    end = TODAY + timedelta(days=3)
    for a in (first, second, kid):
        _membership(admin_client, plan, a, TODAY - timedelta(days=27), end)
    _rule(db, seed, user_ids=[seed.admin.id])

    # T2: nothing chosen -> in the application only.
    _scan(db)
    mine = _mine(db, user)
    assert {d.channel for d in mine} == {"in_app"}
    # T5: one per child, each naming the child; the link is the cabinet's.
    assert sorted(d.athlete_id for d in mine) == sorted([first, second])
    titles = sorted(d.title for d in mine)
    assert titles[0].startswith("Оля:") and titles[1].startswith("Петро:")
    assert all(end.strftime("%d.%m.%Y") in d.title for d in mine)
    assert all(d.link == f"/my/payment?a={d.athlete_id}" for d in mine)
    # T4: the other family hears only about its own child, without a name (one child).
    theirs = _mine(db, stranger)
    assert [d.athlete_id for d in theirs] == [kid]
    assert not theirs[0].title.startswith("Чужинець")
    # The staff recipients are unchanged: the administrator, about all three.
    staff = _mine(db, seed.admin)
    assert len(staff) == 3 and all(d.athlete_id is None for d in staff)
    assert all(d.link.startswith("/athletes/") for d in staff if d.link)
    # Once per occasion: a second scan queues nothing.
    assert _scan(db) == 0

    # T4 with channels: Telegram and e-mail after the person switched them on.
    _link_telegram(db, parent, 7001)
    _set_email(db, user, "parent@example.com")
    _choose(parent, "in_app", "telegram", "email")
    db.execute(Delivery.__table__.delete())
    db.commit()
    _scan(db)
    channels = sorted((d.channel, d.recipient) for d in _mine(db, user) if d.athlete_id == first)
    assert channels == [
        ("email", "parent@example.com"),
        ("in_app", user.id),
        ("telegram", "7001"),
    ]
    assert {d.channel for d in _mine(db, stranger)} == {"in_app"}


def test_rule_switch_on_the_form_and_reach_today(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _parent, first, second, _ = _family(app, admin_client, db)
    plan = _plan(admin_client)
    for a in (first, second):
        _membership(admin_client, plan, a, TODAY - timedelta(days=27), TODAY + timedelta(days=3))
    # A rule only for the cabinets needs no staff recipient.
    r = admin_client.post(
        "/api/v1/notifications/rules",
        json={
            "name": "Кабінети",
            "kind": "membership_expiring",
            "days_before": 3,
            "to_cabinets": True,
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["to_cabinets"] is True
    page = admin_client.get(f"/notifications/rules/{r.json()['id']}").text
    assert "data-to-cabinets" in page and "Сьогодні отримають: 1." in page
    # Not offered for a birthday: the switch is dropped, and a staff recipient is needed.
    r = admin_client.post(
        "/api/v1/notifications/rules",
        json={"name": "ДН", "kind": "birthday", "to_cabinets": True},
    )
    assert r.status_code == 422


# ---- T3: Telegram linking, /stop, unlinking ---------------------------------------------------


def test_t3_telegram_link_stop_and_unlink(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    parent, _, _, user = _family(app, admin_client, db)
    # Not before linking.
    _choose(parent, "in_app", "telegram", expect=422)
    _link_telegram(db, parent, 7002)
    s = parent.get("/api/v1/my/notifications/settings").json()
    assert s["telegram_linked"] and "telegram" in s["channels"]
    # /stop in the bot switches the channel off and keeps the link.
    _bot_says(db, 7002, "/stop")
    db.expire_all()
    pref = db.scalar(select(NotificationPref).where(NotificationPref.user_id == user.id))
    assert pref is not None and "telegram" not in pref.channels and pref.telegram_chat_id
    # Switched on again, then unlinked from the page.
    _choose(parent, "in_app", "telegram")
    r = parent.delete("/api/v1/my/notifications/telegram/link")
    assert r.status_code == 200 and not r.json()["telegram_linked"]
    assert r.json()["channels"] == ["in_app"]
    # E-mail needs the account's own address.
    _choose(parent, "in_app", "email", expect=422)
    _set_email(db, user, "p@example.com")
    assert _choose(parent, "in_app", "email")["channels"] == ["in_app", "email"]
    # A staff member's /stop does not touch the staff's own settings.
    admin_pref = NotificationPref(
        user_id=_user(db, "admin").id, channels=["in_app", "telegram"], telegram_chat_id="7100"
    )
    db.add(admin_pref)
    db.commit()
    _bot_says(db, 7100, "/stop")
    db.expire_all()
    assert "telegram" in db.get(NotificationPref, admin_pref.id).channels  # type: ignore[union-attr]


# ---- T6: re-checked before sending ------------------------------------------------------------


def test_t6_nothing_after_the_link_ends_the_18th_birthday_or_deactivation(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    parent, first, second, user = _family(app, admin_client, db)
    _o, kid, stranger = _other_family(app, admin_client, db)
    plan = _plan(admin_client)
    for a in (first, second, kid):
        _membership(admin_client, plan, a, TODAY - timedelta(days=27), TODAY + timedelta(days=3))
    _rule(db, seed)
    _scan(db)
    assert len(_mine(db, user)) == 2 and len(_mine(db, stranger)) == 1
    # Queued before; now: the first child's link ends, the second child turns 18.
    link = db.scalar(
        select(PortalLink).where(PortalLink.user_id == user.id, PortalLink.athlete_id == first)
    )
    assert link is not None
    r = admin_client.delete(f"/api/v1/athletes/{first}/account/links/{link.id}")
    assert r.status_code == 204
    db.execute(update(Athlete).where(Athlete.id == second).values(birth_date=_born(18)))
    # The other parent's account is deactivated.
    db.execute(update(User).where(User.id == stranger.id).values(is_active=False))
    db.commit()
    stats = delivery.dispatch(db, _settings(), "dev", timezone="Europe/Kyiv", now=_now("10:05"))
    assert stats["cancelled"] == 3 and stats["sent"] == 0
    assert {d.status for d in _mine(db, user) + _mine(db, stranger)} == {"cancelled"}
    assert parent.get("/api/v1/my/notifications").json() == []
    # And nothing new is queued for them.
    db.execute(Delivery.__table__.delete())
    db.commit()
    assert _scan(db) == 0


# ---- T7, T8, T9: events ------------------------------------------------------------------------


def test_t7_the_club_answers_in_the_messages(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    parent, first, _second, user = _family(app, admin_client, db)
    _o, kid, stranger = _other_family(app, admin_client, db)
    r = admin_client.post(
        f"/api/v1/messages/threads/{first}", json={"body": "Відповідь клубу про форму"}
    )
    assert r.status_code == 201, r.text
    told = _mine(db, user, kind="my.club_reply")
    assert len(told) == 1
    d = told[0]
    assert d.link == f"/my/messages?a={first}" and d.athlete_id == first
    assert "форму" not in d.title + d.body and d.title.startswith("Оля:")
    assert _mine(db, stranger) == []
    # The account's own message tells the staff, not itself.
    r = parent.post(f"/api/v1/my/athletes/{first}/messages", json={"body": "Дякую"})
    assert r.status_code in (200, 201), r.text
    assert len(_mine(db, user, kind="my.club_reply")) == 1
    del kid


def test_t7_answers_in_the_same_ten_minutes_make_one_notice(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """Counted from the last notice, also over the edge of a fixed ten-minute bucket of
    the dedup key (as for the staff). The test sets the time of each answer and notice
    instead of reading the clock."""
    from app.modules.messages.models import CabinetMessage

    _parent, first, _second, user = _family(app, admin_client, db)
    start = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)  # a bucket begins here

    def answer(at: datetime) -> int:
        message = CabinetMessage(
            club_id=seed.club.id,
            athlete_id=first,
            body="Відповідь",
            from_staff=True,
            author_name="Адмін",
            created_at=at,
        )
        db.add(message)
        db.commit()
        cabinet.on_club_reply(db, seed.club.id, message.id, cap=10, timezone="Europe/Kyiv")
        return len(_mine(db, user, kind="my.club_reply"))

    def last_notice(**values: Any) -> None:
        newest = max(_mine(db, user, kind="my.club_reply"), key=lambda d: d.id)
        db.execute(update(Delivery).where(Delivery.id == newest.id).values(**values))
        db.commit()

    assert answer(start) == 1
    last_notice(created_at=start)
    assert answer(start + timedelta(minutes=9, seconds=59)) == 1  # the same bucket
    assert answer(start + timedelta(minutes=10)) == 2  # ten minutes later: a new one
    last_notice(created_at=start + timedelta(minutes=19, seconds=55))
    assert answer(start + timedelta(minutes=20, seconds=5)) == 2  # the next bucket, but just told
    last_notice(status="cancelled")  # that notice will never arrive
    assert answer(start + timedelta(minutes=20, seconds=10)) == 3


def test_t8_announcements_to_a_club_and_to_everybody(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    south = club(admin_client, "Південь")
    in_club = _athlete(admin_client, "Південний", _born(11), member_club=south)
    elsewhere = _athlete(admin_client, "Інший", _born(11))
    a = _join(app, _invite(admin_client, in_club, "parent")["url"], "south1")
    b = _join(app, _invite(admin_client, elsewhere, "parent")["url"], "other1")
    ua, ub = _user(db, "south1"), _user(db, "other1")
    r = admin_client.post(
        "/api/v1/messages/announcements",
        json={"title": "Збори клубу Південь", "body": "Текст", "target": f"club:{south}"},
    )
    assert r.status_code == 201, r.text
    told = _mine(db, ua, kind="my.announcement")
    assert len(told) == 1 and told[0].body == "Збори клубу Південь"
    assert told[0].link == f"/my/messages?a={in_club}"
    assert _mine(db, ub, kind="my.announcement") == []
    r = admin_client.post(
        "/api/v1/messages/announcements",
        json={"title": "Для всіх", "body": "Текст", "target": "all"},
    )
    assert r.status_code == 201, r.text
    assert len(_mine(db, ua, kind="my.announcement")) == 2
    assert len(_mine(db, ub, kind="my.announcement")) == 1
    del a, b


def test_t8_an_announcement_to_300_cabinets(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """300 accounts, one athlete each: 300 in-app notices, queued in batches. The time is
    printed for the report (run with -s)."""
    from app.modules.messages.models import CabinetAnnouncement

    now = utcnow()
    for i in range(300):
        a = Athlete(
            club_id=seed.club.id,
            last_name=f"Масовий{i:03d}",
            first_name="Тест",
            birth_date=_born(10),
        )
        u = User(username=f"bulk{i:03d}", display_name=f"Bulk {i}", password_hash="x")
        db.add_all([a, u])
        db.flush()
        db.add(UserClub(user_id=u.id, club_id=seed.club.id, role=Role.ATHLETE.value))
        db.add(PortalLink(club_id=seed.club.id, user_id=u.id, athlete_id=a.id, relation="parent"))
    news = CabinetAnnouncement(
        club_id=seed.club.id, title="Усім", body="Текст", audience="all", author_name="Адмін"
    )
    db.add(news)
    db.commit()
    started = clock.perf_counter()
    n = cabinet.on_announcement(db, seed.club.id, news.id, cap=10, timezone="Europe/Kyiv")
    took = clock.perf_counter() - started
    print(f"\nAnnouncement to 300 cabinets: {n} deliveries in {took:.2f} s")
    assert n == 300
    assert took < 60
    assert utcnow() >= now


def test_t9_a_change_request_is_decided(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    parent, first, _second, user = _family(app, admin_client, db)
    r = parent.post(f"/api/v1/my/athletes/{first}/changes", json={"phone": "+380509998877"})
    assert r.status_code == 200 and r.json(), r.text
    change_id = r.json()[0]["id"]
    r = admin_client.post(f"/api/v1/changes/{change_id}/reject", json={"note": "Не той номер"})
    assert r.status_code == 200, r.text
    told = _mine(db, user, kind="my.change_decided")
    assert len(told) == 1
    assert "відхилено" in told[0].title and "Не той номер" in told[0].body
    r = parent.post(f"/api/v1/my/athletes/{first}/changes", json={"phone": "+380501234567"})
    change_id = r.json()[0]["id"]
    r = admin_client.post(f"/api/v1/changes/{change_id}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    told = _mine(db, user, kind="my.change_decided")
    assert len(told) == 2 and "схвалено" in told[1].title
    # The staff's own changes tell no cabinet.
    assert all(d.recipient_user_id == user.id for d in _all(db) if d.kind == "my.change_decided")


# ---- T10: the debt goes to the parents ----------------------------------------------------------


def test_t10_a_self_account_aged_15_to_17_gets_no_debt_notice(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    teen = _athlete(admin_client, "Підліток", _born(16))
    me = _join(app, _invite(admin_client, teen, "self")["url"], "teen")
    mum = _join(app, _invite(admin_client, teen, "parent")["url"], "mum")
    plan = _plan(admin_client)
    _membership(admin_client, plan, teen, TODAY, TODAY + timedelta(days=30))
    _rule(db, seed, kind="membership_debt", days_before=0)
    _scan(db)
    assert _mine(db, _user(db, "teen")) == []
    told = _mine(db, _user(db, "mum"))
    assert len(told) == 1 and "1 200" in told[0].body.replace("\xa0", " ")
    # Other kinds reach the teenager too.
    _rule(db, seed, kind="membership_expiring", days_before=30)
    _scan(db)
    assert [d.kind for d in _mine(db, _user(db, "teen"))] == ["my.membership_expiring"]
    del me, mum


# ---- T11: quiet hours and the daily cap ---------------------------------------------------------


def test_t11_quiet_hours_and_the_daily_cap(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    parent, first, _second, user = _family(app, admin_client, db)
    _link_telegram(db, parent, 7003)
    for i in range(3):
        r = admin_client.post(
            "/api/v1/messages/announcements",
            json={"title": f"Новина {i}", "body": "Текст", "target": "all"},
        )
        assert r.status_code == 201
    # The cap applies per account, day and channel; set low through the setting.
    db.execute(Delivery.__table__.delete())
    db.commit()
    from app.modules.messages.models import CabinetAnnouncement

    ids = list(db.scalars(select(CabinetAnnouncement.id)))
    for news_id in ids:
        cabinet.on_announcement(db, seed.club.id, news_id, cap=2, timezone="Europe/Kyiv")
    tg = _mine(db, user, channel="telegram")
    assert len(tg) == 2  # 3 announcements x 2 children = 6 notices; Telegram stops at 2
    assert len(_mine(db, user, channel="in_app")) == 6  # the rest stay in the application

    # Quiet hours: at 22:30 the Telegram notices wait until 08:00, the in-app ones go.
    late = datetime(TODAY.year, TODAY.month, TODAY.day, 22, 30, tzinfo=TZ).astimezone(UTC)
    stats = delivery.dispatch(db, _settings(), "dev", now=late, timezone="Europe/Kyiv")
    assert stats["sent"] == 6 and stats["deferred"] == 2
    morning = datetime.combine(TODAY + timedelta(days=1), datetime.min.time(), tzinfo=TZ)
    morning = morning.replace(hour=8).astimezone(UTC)
    for d in _mine(db, user, channel="telegram"):
        assert d.status == "queued"
        assert d.next_attempt_at is not None
        assert d.next_attempt_at.replace(tzinfo=UTC) == morning
    stats = delivery.dispatch(
        db, _settings(), "dev", now=morning + timedelta(minutes=1), timezone="Europe/Kyiv"
    )
    assert stats["sent"] == 2
    assert cabinet.quiet_until(_now("12:00"), "Europe/Kyiv", "21:00", "08:00") is None
    del first


# ---- T12: switched off --------------------------------------------------------------------------


def test_t12_module_off_for_the_role_or_cabinets_off(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    parent, first, second, user = _family(app, admin_client, db)
    plan = _plan(admin_client)
    for a in (first, second):
        _membership(admin_client, plan, a, TODAY - timedelta(days=27), TODAY + timedelta(days=3))
    _rule(db, seed)
    disable_module(admin_client, "notifications", "athlete")
    assert parent.get("/my/notifications").status_code == 404
    assert parent.get("/api/v1/my/notifications").status_code == 404
    assert 'href="/my/notifications"' not in parent.get("/my").text
    assert _scan(db) == 0
    r = admin_client.post(f"/api/v1/messages/threads/{first}", json={"body": "Відповідь"})
    assert r.status_code == 201
    assert _mine(db, user) == []
    # The staff keeps its own.
    assert admin_client.get("/me/notifications").status_code == 200


def test_t12_cabinets_off(app: FastAPI, admin_client: TestClient, db: Session, seed: Seed) -> None:
    parent, first, second, user = _family(app, admin_client, db)
    plan = _plan(admin_client)
    for a in (first, second):
        _membership(admin_client, plan, a, TODAY - timedelta(days=27), TODAY + timedelta(days=3))
    _rule(db, seed)
    disable_module(admin_client, "portal", "athlete")
    assert parent.get("/my/notifications").status_code == 404
    assert parent.get("/api/v1/my/notifications").status_code == 404
    assert parent.get("/api/v1/my/notifications/settings").status_code == 404
    assert _scan(db) == 0
    assert _mine(db, user) == []


@pytest.mark.parametrize("module", ["notifications", "portal"])
def test_t12_what_is_queued_is_cancelled_once_switched_off(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, module: str
) -> None:
    """Queued while everything was on; the module (or the cabinets) is then switched off
    for the role: nothing of it goes out, in the application either."""
    parent, first, second, user = _family(app, admin_client, db)
    plan = _plan(admin_client)
    for a in (first, second):
        _membership(admin_client, plan, a, TODAY - timedelta(days=27), TODAY + timedelta(days=3))
    _rule(db, seed, user_ids=[seed.admin.id])
    _scan(db)
    assert {d.status for d in _mine(db, user)} == {"queued"} and len(_mine(db, user)) == 2
    disable_module(admin_client, module, "athlete")
    stats = delivery.dispatch(db, _settings(), "dev", timezone="Europe/Kyiv", now=_now("10:05"))
    assert stats["cancelled"] == 2
    assert {d.status for d in _mine(db, user)} == {"cancelled"}
    # The staff's own reminders of the same rule still go out.
    assert {d.status for d in _mine(db, seed.admin)} == {"sent"}
    del parent


# ---- T13: no other athlete, no staff page -------------------------------------------------------


def test_t13_texts_name_only_the_own_athlete_and_link_to_the_cabinet(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """Every kind, for two families side by side: what is said, that it
    says nothing about anybody else and nothing internal, and where the link leads."""
    from app.modules.medical.models import MedicalCertificate

    parent, first, second, user = _family(app, admin_client, db)
    other, kid, stranger = _other_family(app, admin_client, db)
    plan = _plan(admin_client)
    ends, cert, policy, starts = (TODAY + timedelta(days=n) for n in (3, 14, 10, 5))
    r = admin_client.post(
        "/api/v1/tournaments",
        json={"name": "Кубок Дніпра", "starts_on": starts.isoformat(), "location": "Дніпро"},
    )
    assert r.status_code == 201, r.text
    for a in (first, second, kid):
        _membership(admin_client, plan, a, TODAY - timedelta(days=27), ends)
        db.add(
            MedicalCertificate(
                club_id=seed.club.id,
                athlete_id=a,
                issued_on=TODAY - timedelta(days=300),
                valid_until=cert,
                issuer="Поліклініка 5",
                note="Астма, обмеження навантажень",
            )
        )
        body = {"provider": "Поліс-Страх", "policy_number": "AB-777", "valid_until": str(policy)}
        assert admin_client.post(f"/api/v1/athletes/{a}/insurance", json=body).status_code == 201
        kimono = admin_client.post("/api/v1/equipment/items", json={"name": "Кімоно", "size": "A1"})
        give = {
            "item_id": kimono.json()["id"],
            "athlete_id": a,
            "due_on": str(TODAY + timedelta(days=7)),
            "note": "Позичили через борг",
        }
        assert admin_client.post("/api/v1/equipment/issues", json=give).status_code == 201
        entry = {"tournament_id": r.json()["id"]}
        assert (
            admin_client.post(f"/api/v1/athletes/{a}/registrations", json=entry).status_code == 201
        )
    db.commit()
    _rule(db, seed)
    _rule(db, seed, kind="membership_debt", days_before=27)
    _rule(db, seed, kind="medical_expiring", days_before=14)
    _rule(db, seed, kind="insurance_expiring", days_before=10)
    _rule(db, seed, kind="equipment_return", days_before=7)
    _rule(db, seed, kind="tournament_upcoming", days_before=5)
    _rule(db, seed, kind="custom", custom_text="Збори батьків", custom_date=TODAY, days_before=0)
    for client, athlete_id, text in ((parent, first, "Олі"), (other, kid, "Чужинцю")):
        admin_client.post(f"/api/v1/messages/threads/{athlete_id}", json={"body": text})
        change = client.post(
            f"/api/v1/my/athletes/{athlete_id}/changes", json={"phone": "+380509998877"}
        ).json()[0]["id"]
        r = admin_client.post(f"/api/v1/changes/{change}/reject", json={"note": "Не той номер"})
        assert r.status_code == 200, r.text
    admin_client.post(
        "/api/v1/messages/announcements", json={"title": "Т", "body": "Т", "target": "all"}
    )
    for name, athlete_id in (("Ранкова", first), ("Вечірня", kid)):
        member_club = club(admin_client, f"Клуб {name}")
        db.execute(
            update(Athlete).where(Athlete.id == athlete_id).values(member_club_id=member_club)
        )
        db.commit()
        group = _group(admin_client, member_club, name)["id"]
        slot = _slot(admin_client, group)["id"]
        _members(admin_client, group, athlete_id)
        url = f"/api/v1/groups/{group}/trainings/{slot}/{TODAY.isoformat()}/change"
        cancelled = {"kind": "cancelled", "reason": f"Причина: {name}"}
        assert admin_client.put(url, json=cancelled).status_code == 200
        assert admin_client.post(f"{url}/notice", json={}).status_code == 200
    _scan(db)
    delivery.dispatch(db, _settings(), "dev", timezone="Europe/Kyiv", now=_now("10:05"))

    def day(value: date) -> str:
        return value.strftime("%d.%m.%Y")

    mine = [d for d in _mine(db, user) if d.athlete_id == first]
    texts = {d.kind.removeprefix("my."): f"{d.title}\n{d.body}" for d in mine}
    assert set(texts) == set(cabinet.KINDS)
    assert texts["membership_expiring"] == (
        f"Оля: 🎫 Абонемент закінчується {day(ends)}\n"
        "Абонемент «Місячний» закінчується (через 3 дні)"
    )
    assert texts["membership_debt"].replace("\xa0", " ") == (
        "Оля: 💳 Абонемент не сплачено\nМісячний: залишок до сплати 1 200 ₴. Оплата — у клубі."
    )
    assert texts["medical_expiring"] == (
        f"Оля: 🩺 Медична довідка дійсна до {day(cert)}\n"
        "Принесіть нову довідку до клубу (через 14 днів)"
    )
    assert texts["insurance_expiring"] == (
        f"Оля: 🛡 Страховка дійсна до {day(policy)}\nПодбайте про нову страховку (через 10 днів)"
    )
    assert texts["tournament_upcoming"] == (
        f"Оля: 🏆 Турнір: Кубок Дніпра\nПочаток {day(starts)}, через 5 днів, Дніпро."
    )
    back = day(TODAY + timedelta(days=7))
    assert texts["equipment_return"] == (
        f"Оля: 🥋 Поверніть спорядження до {back}\nКімоно A1: повернути до {back} (через 7 днів)"
    )
    assert texts["custom"] == f"Оля: Збори батьків\nДата: {day(TODAY)}"
    assert texts["club_reply"] == (
        "Оля: 💬 Клуб відповів у повідомленнях\n"
        "Відкрийте «Повідомлення» в кабінеті, щоб прочитати відповідь."
    )
    assert texts["announcement"] == "Оля: 📣 Нове оголошення клубу\nТ"
    assert texts["change_decided"] == (
        "Оля: ❌ Ваш запит на зміну даних відхилено\nКоментар клубу: Не той номер"
    )
    assert texts["session_change"].startswith("Оля: ") and "Ранкова" in texts["session_change"]
    internal = ("Астма", "Поліклініка", "AB-777", "Поліс-Страх", "Позичили")
    for owner, foreign in (
        (user, ("Чужинець", "Чужий", "Вечірня")),
        (stranger, ("Оля", "Петро", "Перша", "Ранкова")),
    ):
        told = _mine(db, owner)
        assert {d.kind.removeprefix("my.") for d in told} == set(cabinet.KINDS)
        for d in told:
            text = d.title + d.body
            assert not any(word in text for word in (*foreign, *internal)), text
            assert d.link is not None and d.link.startswith("/my"), d.link
            assert "/athletes/" not in d.link
    notices = parent.get("/api/v1/my/notifications").json()
    assert notices and all((n["link"] or "/my").startswith("/my") for n in notices)
    assert "Збори батьків" in parent.get("/my/notifications").text
    del second


# ---- Consent: the kinds ---------------------------------------------------------------------


def _ticked(page: str) -> list[str]:
    """The kinds whose boxes are ticked on the cabinet's settings form."""
    return re.findall(r'name="kinds" value="([a-z_]+)" checked', page)


def _pref(db: Session, user: User) -> NotificationPref:
    db.expire_all()
    pref = db.scalar(select(NotificationPref).where(NotificationPref.user_id == user.id))
    assert pref is not None
    return pref


def test_unticking_every_kind_means_none(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    parent, first, second, user = _family(app, admin_client, db)
    other, kid, stranger = _other_family(app, admin_client, db)
    plan = _plan(admin_client)
    for a in (first, second, kid):
        _membership(admin_client, plan, a, TODAY - timedelta(days=27), TODAY + timedelta(days=3))
    rule = _rule(db, seed)
    # Nothing stored yet: every kind, and every box is ticked.
    assert cabinet.wants(None, "membership_debt")
    assert _ticked(parent.get("/my/notifications").text) == list(cabinet.KINDS)
    assert "Сьогодні отримають: 2." in admin_client.get(f"/notifications/rules/{rule.id}").text
    # The form with every box unticked: a browser then sends no "kinds" field at all.
    r = parent.post("/my/notifications", data={"channels": "in_app"}, follow_redirects=False)
    assert r.status_code == 303, r.text
    pref = _pref(db, user)
    assert pref.kinds == [] and not cabinet.wants(pref, "membership_debt")
    # The page and the API show what is stored, not "everything" again.
    assert _ticked(parent.get("/my/notifications").text) == []
    assert parent.get("/api/v1/my/notifications/settings").json()["kinds"] == []
    # Nothing is queued for the account, in the application either; others are not affected.
    _scan(db)
    assert _mine(db, user) == [] and len(_mine(db, stranger)) == 1
    assert "Сьогодні отримають: 1." in admin_client.get(f"/notifications/rules/{rule.id}").text
    # The API: an empty list is none, a field left out keeps what is stored.
    assert _choose(other, "in_app", kinds=[])["kinds"] == []
    assert _choose(other, "in_app")["kinds"] == []
    assert _choose(parent, "in_app", kinds=["announcement"])["kinds"] == ["announcement"]
    assert _ticked(parent.get("/my/notifications").text) == ["announcement"]
    _choose(parent, "in_app", kinds=["birthday"], expect=422)  # not a cabinet's kind


def test_a_kind_unticked_while_the_notice_waits_cancels_it(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    parent, first, second, user = _family(app, admin_client, db)
    _other, kid, stranger = _other_family(app, admin_client, db)
    plan = _plan(admin_client)
    for a in (first, second, kid):
        _membership(admin_client, plan, a, TODAY - timedelta(days=27), TODAY + timedelta(days=3))
    _rule(db, seed)
    _scan(db)
    assert len(_mine(db, user)) == 2 and len(_mine(db, stranger)) == 1
    _choose(parent, "in_app", kinds=["announcement"])
    stats = delivery.dispatch(db, _settings(), "dev", timezone="Europe/Kyiv", now=_now("10:05"))
    assert stats["cancelled"] == 2 and stats["sent"] == 1
    assert {d.status for d in _mine(db, user)} == {"cancelled"}
    assert parent.get("/api/v1/my/notifications").json() == []


def test_unlinking_telegram_on_a_fresh_account_keeps_every_kind(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    """Neither account has stored settings: unlinking must not store the staff's kinds,
    which lack the club's answer, announcements and decisions."""
    parent, first, _second, user = _family(app, admin_client, db)
    other, kid, stranger = _other_family(app, admin_client, db)
    r = parent.delete("/api/v1/my/notifications/telegram/link")
    assert r.status_code == 200 and r.json()["kinds"] == list(cabinet.KINDS)
    r = other.post("/my/notifications/telegram/unlink", follow_redirects=False)
    assert r.status_code == 303
    assert _pref(db, user).kinds == _pref(db, stranger).kinds == list(cabinet.KINDS)
    assert _ticked(other.get("/my/notifications").text) == list(cabinet.KINDS)
    for athlete_id in (first, kid):
        r = admin_client.post(f"/api/v1/messages/threads/{athlete_id}", json={"body": "Відповідь"})
        assert r.status_code == 201, r.text
    assert len(_mine(db, user, kind="my.club_reply")) == 1
    assert len(_mine(db, stranger, kind="my.club_reply")) == 1


# ---- Tournaments: only those still entered ------------------------------------------------------


def test_tournament_reminder_only_for_those_still_entered(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """Entered, withdrawn and not entered: only the first is reminded, as the cabinet
    marks only that child as entered."""
    from app.modules.competitions.models import Registration

    parent, first, second, user = _family(app, admin_client, db)
    _other, kid, stranger = _other_family(app, admin_client, db)
    starts = TODAY + timedelta(days=5)
    r = admin_client.post(
        "/api/v1/tournaments",
        json={"name": "Кубок Дніпра", "starts_on": starts.isoformat(), "location": "Дніпро"},
    )
    assert r.status_code == 201, r.text
    for a in (first, second):
        entry = {"tournament_id": r.json()["id"]}
        assert (
            admin_client.post(f"/api/v1/athletes/{a}/registrations", json=entry).status_code == 201
        )
    db.execute(
        update(Registration).where(Registration.athlete_id == second).values(status="withdrawn")
    )
    db.commit()
    rule = _rule(db, seed, kind="tournament_upcoming", days_before=5)
    assert cabinet.reach_today(db, rule, TODAY) == 1
    _scan(db)
    told = _mine(db, user)
    assert [(d.athlete_id, d.kind) for d in told] == [(first, "my.tournament_upcoming")]
    assert (
        told[0].title == "Оля: 🏆 Турнір: Кубок Дніпра" and told[0].link == f"/my/results?a={first}"
    )
    assert _mine(db, stranger) == []
    # The cabinet shows a coming tournament to both, and only the first child as entered.
    for athlete, entered in ((first, True), (second, False)):
        rows = parent.get(f"/api/v1/my/athletes/{athlete}/tournaments").json()
        assert [(t["name"], t["entered"]) for t in rows] == [("Кубок Дніпра", entered)]
        assert ("Заявлено" in parent.get(f"/my/results?a={athlete}").text) is entered
    del kid


# ---- /stop --------------------------------------------------------------------------------------


def _poll(db: Session, bot: FakeBot, chat_id: int, text: str) -> list[str]:
    """One message to the bot through the real poll loop, so every update handler of the
    application sees it. Returns what the bot answered to that chat."""
    number = len(bot.updates) + 1
    bot.updates.append(
        {
            "update_id": number,
            "message": {
                "message_id": number,
                "chat": {"id": chat_id, "type": "private"},
                "from": {"id": chat_id, "first_name": "Олена"},
                "date": 0,
                "text": text,
            },
        }
    )
    before = len(bot.sent())
    db.expire_all()  # the poll runs in its own session in production
    delivery.telegram_poll(
        db, _settings(dry_run=False, telegram_bot_token=FAKE_TOKEN), bot.channel()
    )
    db.expire_all()
    return [b["text"] for b in bot.sent()[before:] if str(b["chat_id"]) == str(chat_id)]


def _staff_pref(db: Session, seed: Seed, chat_id: int) -> None:
    db.add(
        NotificationPref(
            user_id=seed.coach.id,
            club_id=seed.club.id,
            kinds=[],
            channels=["in_app", "telegram"],
            telegram_chat_id=str(chat_id),
        )
    )
    db.commit()


HUB_STOPPED = "Розсилки вимкнено. Щоб увімкнути знову, надішліть /start."
CABINET_STOPPED = (
    "Сповіщення в Telegram вимкнено. Увімкнути знову можна в особистому кабінеті, "
    "розділ «Сповіщення»."
)


@pytest.mark.parametrize("staff_first", [True, False])
def test_stop_in_a_chat_shared_by_a_staff_and_a_cabinet_account(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, staff_first: bool
) -> None:
    """A coach who is also a parent: one Telegram chat, a staff account and a cabinet
    account. Whichever row the database gives first, ``/stop`` switches the cabinet off
    and leaves the staff's settings alone. The Telegram hub is on here and answers for
    its own mailings; the cabinet's answer says where to switch the notices on again."""
    parent, _first, _second, user = _family(app, admin_client, db)
    if staff_first:
        _staff_pref(db, seed, 7200)
    _link_telegram(db, parent, 7200)
    if not staff_first:
        _staff_pref(db, seed, 7200)
    rows = list(
        db.scalars(select(NotificationPref).where(NotificationPref.telegram_chat_id == "7200"))
    )
    assert rows[0].user_id == (seed.coach.id if staff_first else user.id)
    answers = _poll(db, FakeBot(), 7200, "/stop")
    assert "telegram" not in _pref(db, user).channels
    assert _pref(db, user).telegram_chat_id == "7200"  # still linked
    assert _pref(db, seed.coach).channels == ["in_app", "telegram"]
    assert sorted(answers) == sorted([CABINET_STOPPED, HUB_STOPPED])


def test_stop_is_answered_by_the_cabinet_when_the_hub_is_off_for_the_club(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    parent, _first, _second, user = _family(app, admin_client, db)
    _link_telegram(db, parent, 7201)
    _staff_pref(db, seed, 7300)
    disable_module(admin_client, "telegram_hub")
    bot = FakeBot()
    assert _poll(db, bot, 7201, "/stop") == [CABINET_STOPPED]
    assert "telegram" not in _pref(db, user).channels
    assert _poll(db, bot, 7201, "/stop") == [CABINET_STOPPED]  # already off: still an answer
    # A chat of the staff only: nothing changes and the cabinet's answer is not for it.
    assert _poll(db, bot, 7300, "/stop") == []
    assert _pref(db, seed.coach).channels == ["in_app", "telegram"]


def test_stop_is_answered_by_the_cabinet_without_the_hub(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent, _first, _second, user = _family(app, admin_client, db)
    _link_telegram(db, parent, 7202)
    monkeypatch.setattr(  # an installation without the Telegram hub
        telegram_updates, "update_handlers", lambda: [delivery.NOTIFICATIONS_HANDLER]
    )
    assert _poll(db, FakeBot(), 7202, "/stop") == [CABINET_STOPPED]
    assert "telegram" not in _pref(db, user).channels


# ---- Announcements: taken down, a training group, a deleted member club, the cost ------------


def _announce(admin: TestClient, title: str, target: str = "all") -> str:
    r = admin.post(
        "/api/v1/messages/announcements", json={"title": title, "body": "Текст", "target": target}
    )
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def test_an_announcement_taken_down_is_not_announced_after_the_quiet_hours(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    parent, _first, _second, user = _family(app, admin_client, db)
    _link_telegram(db, parent, 7004)
    _stays, closed, removed = (_announce(admin_client, t) for t in ("Лишається", "Закрите", "Геть"))
    # In the evening the application shows them at once; Telegram waits for the morning.
    stats = delivery.dispatch(db, _settings(), "dev", now=_now("21:30"), timezone="Europe/Kyiv")
    assert stats["sent"] == 6 and stats["deferred"] == 6  # three announcements, two children
    r = admin_client.post(f"/api/v1/messages/announcements/{closed}/close")
    assert r.status_code == 200, r.text
    assert admin_client.delete(f"/api/v1/messages/announcements/{removed}").status_code == 204
    morning = _now("08:01", TODAY + timedelta(days=1))
    stats = delivery.dispatch(db, _settings(), "dev", now=morning, timezone="Europe/Kyiv")
    assert stats["sent"] == 2 and stats["cancelled"] == 4
    telegram = _mine(db, user, channel="telegram")
    assert sorted((d.body, d.status) for d in telegram) == [
        ("Геть", "cancelled"),
        ("Геть", "cancelled"),
        ("Закрите", "cancelled"),
        ("Закрите", "cancelled"),
        ("Лишається", "sent"),
        ("Лишається", "sent"),
    ]


def test_t8_an_announcement_to_a_training_group(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    from app.modules.groups.models import TrainingGroup, TrainingGroupMember

    south = club(admin_client, "Південь")
    ids = [
        _athlete(admin_client, name, _born(11), member_club=south)
        for name in ("Груповий", "Колишній", "Сторонній")
    ]
    users = []
    for i, athlete_id in enumerate(ids):
        _join(app, _invite(admin_client, athlete_id, "parent")["url"], f"group{i}")
        users.append(_user(db, f"group{i}"))
    group = TrainingGroup(club_id=seed.club.id, member_club_id=south, name="Діти вечір")
    db.add(group)
    db.flush()
    for athlete_id, left in ((ids[0], None), (ids[1], TODAY - timedelta(days=1))):
        db.add(
            TrainingGroupMember(
                club_id=seed.club.id,
                group_id=group.id,
                athlete_id=athlete_id,
                joined_on=TODAY - timedelta(days=30),
                left_on=left,
            )
        )
    db.commit()
    _announce(admin_client, "Групі", f"group:{group.id}")
    told = [len(_mine(db, u, kind="my.announcement")) for u in users]
    assert told == [1, 0, 0]  # in the group today; left it yesterday; never was in it
    # With the groups module off there is no such audience: as in the cabinet itself.
    from app.modules.messages.models import CabinetAnnouncement

    disable_module(admin_client, "groups")
    news = CabinetAnnouncement(
        club_id=seed.club.id, title="Ще", body="Т", audience="group", audience_id=group.id
    )
    db.add(news)
    db.commit()
    assert cabinet.on_announcement(db, seed.club.id, news.id, cap=10, timezone="Europe/Kyiv") == 0


def test_an_announcement_to_a_deleted_member_club_reaches_no_cabinet(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    from app.modules.messages.models import CabinetAnnouncement

    south = club(admin_client, "Південь")
    in_club = _athlete(admin_client, "Південний", _born(11), member_club=south)
    _join(app, _invite(admin_client, in_club, "parent")["url"], "south1")
    user = _user(db, "south1")
    # Published while the club was there: queued for its cabinet.
    _announce(admin_client, "Збори клубу", f"club:{south}")
    assert [d.status for d in _mine(db, user, kind="my.announcement")] == ["queued"]
    r = admin_client.post(f"/admin/member-clubs/{south}/delete", follow_redirects=False)
    assert r.status_code == 303, r.text
    # The athlete is now "without a club": what was queued is not sent...
    stats = delivery.dispatch(db, _settings(), "dev", timezone="Europe/Kyiv", now=_now("10:05"))
    assert stats["cancelled"] == 1 and stats["sent"] == 0
    # ...and an announcement that still names the deleted club reaches nobody.
    news = CabinetAnnouncement(
        club_id=seed.club.id, title="Після", body="Т", audience="club", audience_id=south
    )
    db.add(news)
    db.commit()
    assert cabinet.on_announcement(db, seed.club.id, news.id, cap=10, timezone="Europe/Kyiv") == 0
    assert [d.status for d in _mine(db, user, kind="my.announcement")] == ["cancelled"]


def test_an_announcement_asks_the_audience_once_per_member_club(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The cheap wins of the fan-out: the audience is asked once per member club, not per
    athlete, and a notice is written by one INSERT (the athlete is not set afterwards)."""
    from app.modules.messages.models import CabinetAnnouncement

    south, north = club(admin_client, "Південь"), club(admin_client, "Північ")
    for i, member_club in enumerate((south, south, south, north, north, None)):
        a = Athlete(
            club_id=seed.club.id,
            last_name=f"Спортсмен{i}",
            first_name="Тест",
            birth_date=_born(10),
            member_club_id=member_club,
        )
        u = User(username=f"cheap{i}", display_name=f"Cheap {i}", password_hash="x")
        db.add_all([a, u])
        db.flush()
        db.add(UserClub(user_id=u.id, club_id=seed.club.id, role=Role.ATHLETE.value))
        db.add(PortalLink(club_id=seed.club.id, user_id=u.id, athlete_id=a.id, relation="parent"))
    news = CabinetAnnouncement(
        club_id=seed.club.id, title="Півдню", body="Т", audience="club", audience_id=south
    )
    db.add(news)
    db.commit()
    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        statements.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        n = cabinet.on_announcement(db, seed.club.id, news.id, cap=10, timezone="Europe/Kyiv")
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert n == 3
    told = _all(db)
    assert len(told) == 3 and all(d.athlete_id and d.kind == "my.announcement" for d in told)
    asked = [s for s in statements if re.match(r"SELECT cabinet_announcement\.id\s+FROM", s)]
    assert len(asked) == 3  # the two member clubs and "without a club"
    assert not [s for s in statements if s.startswith("UPDATE notification_delivery")]


# ---- Rules: a deleted member club, the form ----------------------------------------------------


def test_a_rule_for_a_deleted_member_club_reminds_nobody(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь")
    in_club = _athlete(admin_client, "Південний", _born(11), member_club=south)
    _join(app, _invite(admin_client, in_club, "parent")["url"], "south1")
    user = _user(db, "south1")
    plan = _plan(admin_client)
    _membership(admin_client, plan, in_club, TODAY - timedelta(days=27), TODAY + timedelta(days=3))
    rule = _rule(db, seed, member_club_id=south, user_ids=[seed.admin.id])
    assert cabinet.reach_today(db, rule, TODAY) == 1
    _scan(db)
    assert len(_mine(db, user)) == 1 and len(_mine(db, seed.admin)) == 1
    db.execute(Delivery.__table__.delete())
    db.commit()
    r = admin_client.post(f"/admin/member-clubs/{south}/delete", follow_redirects=False)
    assert r.status_code == 303, r.text
    # The club is gone, its athletes are "without a club": the rule reports on nobody.
    assert cabinet.reach_today(db, rule, TODAY) == 0
    assert _scan(db) == 0 and _all(db) == []


def test_rule_form_shows_the_switch_only_where_it_works_and_keeps_it_with_cabinets_off(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    def switch(page: str) -> str:
        found = re.search(r"<div data-to-cabinets[^>]*>", page)
        assert found is not None
        return found.group(0)

    rule = _rule(db, seed, user_ids=[seed.admin.id])
    url = f"/notifications/rules/{rule.id}"
    # Shown by the kind chosen in the form (Alpine), for the kinds that support it only.
    shown = switch(admin_client.get(url).text)
    assert ".includes(kind)" in shown and "x-cloak" not in shown
    assert all(f'"{kind}"' in shown for kind in cabinet.RULE_KINDS)
    assert not any(kind in shown for kind in ("birthday", "result_added", "team_departure"))
    assert "x-cloak" in switch(admin_client.get("/notifications/rules/new").text)  # a birthday

    def save(**fields: str) -> None:
        data = {
            "name": "Абонементи",
            "kind": "membership_expiring",
            "days_before": "3",
            "send_time": "09:00",
            "enabled": "true",
            "user_ids": seed.admin.id,
            **fields,
        }
        assert admin_client.post(url, data=data, follow_redirects=False).status_code == 303
        db.expire_all()

    # With the cabinets off the switch is not on the form: saving must not reset it.
    disable_module(admin_client, "portal", "athlete")
    assert "data-to-cabinets" not in admin_client.get(url).text
    save()
    assert rule.name == "Абонементи" and rule.to_cabinets is True
    # With the cabinets on, the box decides: unticked switches it off, ticked on again.
    r = admin_client.put(
        "/api/v1/admin/modules", json={"module": "portal", "role": "athlete", "enabled": True}
    )
    assert r.status_code == 204, r.text
    save()
    assert rule.to_cabinets is False
    save(to_cabinets="true")
    assert rule.to_cabinets is True
    # A kind that does not support it drops the switch whatever the hidden box says.
    save(kind="birthday", to_cabinets="true")
    assert rule.kind == "birthday" and rule.to_cabinets is False


# ---- The page tells the configured limits; the e-mail tells how to stop --------------------------


def test_the_page_shows_the_configured_quiet_hours_and_cap(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent, *_ = _family(app, admin_client, db)

    def page(**settings: Any) -> str:
        monkeypatch.setattr(cabinet_router, "get_notify_settings", lambda: _settings(**settings))
        return str(parent.get("/my/notifications").text)

    text = page(quiet_from="22:30", quiet_until="07:15", cabinet_daily_cap=4)
    assert "З 22:30 до 07:15 у Telegram і на пошту нічого не надходить" in text
    assert "чекають до 07:15" in text and "21:00" not in text and "08:00" not in text
    assert "Обмеження на день: 4 у Telegram і 4 на пошту" in text
    # No quiet hours configured: the page does not claim any.
    text = page(quiet_from="08:00", quiet_until="08:00")
    assert "data-quiet" not in text and "нічого не надходить" not in text


def test_an_e_mail_says_how_to_switch_it_off(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    parent, first, second, user = _family(app, admin_client, db)
    _set_email(db, user, "parent@example.com")
    _choose(parent, "in_app", "email")
    plan = _plan(admin_client)
    for a in (first, second):
        _membership(admin_client, plan, a, TODAY - timedelta(days=27), TODAY + timedelta(days=3))
    _rule(db, seed, emails=["office@example.com"])  # the staff's address gets its own letters

    def letters(**kw: Any) -> dict[str, list[str]]:
        db.execute(Delivery.__table__.delete())
        db.commit()
        _scan(db)
        FakeSMTP.instances.clear()
        s = _settings(dry_run=False, smtp_host="smtp.test", smtp_from="club@example.com", **kw)
        channels = {
            "in_app": InAppChannel(db),
            "telegram": LogChannel("telegram"),
            "email": EmailChannel(s, _smtp()),
        }
        delivery.dispatch(
            db, s, "prod", channels=channels, now=_now("10:05"), timezone="Europe/Kyiv"
        )
        out: dict[str, list[str]] = {}
        for smtp in FakeSMTP.instances:
            for mail in smtp.messages:
                out.setdefault(mail["To"], []).append(mail.get_content())
        return out

    how = "Ви отримали цей лист, бо увімкнули сповіщення поштою. Вимкнути або змінити: "
    sent = letters(public_url="https://club.example")
    assert len(sent["parent@example.com"]) == 2  # one per child
    for text in sent["parent@example.com"]:
        assert how + "https://club.example/my/notifications" in text
        assert "https://club.example/my/payment?a=" in text and "/athletes/" not in text
    assert len(sent["office@example.com"]) == 2
    assert not any("Вимкнути" in text for text in sent["office@example.com"])
    # Without a public address there is no link to give: the place is named in words.
    sent = letters()
    for text in sent["parent@example.com"]:
        assert how + "«Сповіщення» в особистому кабінеті" in text


# ---- The manual ----------------------------------------------------------------------------------


def test_the_manual_has_a_chapter_about_the_page(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    parent, *_ = _family(app, admin_client, db)
    assert 'href="/help/my-notifications"' in parent.get("/help").text
    chapter = parent.get("/help/my-notifications")
    assert (
        chapter.status_code == 200 and 'href="/my/notifications" data-manual-open' in chapter.text
    )
    # The staff reads it to help the parents; it has no such page of its own to open.
    chapter = admin_client.get("/help/my-notifications")
    assert chapter.status_code == 200 and "data-manual-open" not in chapter.text
    # The chapter goes away with the module.
    disable_module(admin_client, "notifications", "athlete")
    assert parent.get("/help/my-notifications").status_code == 404


# ---- Quiet hours after midnight ----------------------------------------------------------------


def test_quiet_hours_after_midnight_end_the_same_morning(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    day = date(2027, 3, 10)

    def until(hhmm: str, start: str = "21:00", end: str = "08:00") -> str | None:
        found = cabinet.quiet_until(_now(hhmm, day), "Europe/Kyiv", start, end)
        return found.astimezone(TZ).strftime("%d %H:%M") if found else None

    assert until("20:59") is None
    assert until("21:00") == until("23:59") == "11 08:00"  # the next morning
    assert until("00:00") == until("00:30") == until("07:59") == "10 08:00"  # this morning
    assert until("08:00") is None
    # Hours inside one day, and no quiet hours at all.
    assert until("12:59", "13:00", "15:00") is None
    assert until("13:00", "13:00", "15:00") == until("14:59", "13:00", "15:00") == "10 15:00"
    assert until("15:00", "13:00", "15:00") is None
    assert until("03:00", "08:00", "08:00") is None

    # The same through the dispatch: at 00:30 Telegram waits until 08:00 of that day.
    parent, _first, _second, user = _family(app, admin_client, db)
    _link_telegram(db, parent, 7005)
    _announce(admin_client, "Нічне")
    stats = delivery.dispatch(db, _settings(), "dev", now=_now("00:30"), timezone="Europe/Kyiv")
    assert stats["sent"] == 2 and stats["deferred"] == 2
    waiting = _mine(db, user, channel="telegram")
    assert {d.status for d in waiting} == {"queued"}
    assert {d.next_attempt_at.replace(tzinfo=UTC) for d in waiting if d.next_attempt_at} == {
        _now("08:00")
    }
    stats = delivery.dispatch(db, _settings(), "dev", now=_now("07:59"), timezone="Europe/Kyiv")
    assert stats["sent"] == 0  # not due yet
    stats = delivery.dispatch(db, _settings(), "dev", now=_now("08:00"), timezone="Europe/Kyiv")
    assert stats["sent"] == 2


@pytest.mark.parametrize("web", [False, True])
def test_wrong_passwords_for_a_link_from_the_cabinet_are_limited(
    app: FastAPI, admin_client: TestClient, db: Session, web: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    configured = _settings(telegram_bot_token="1:x")  # the page has the form
    monkeypatch.setattr(cabinet_router, "get_notify_settings", lambda: configured)
    parent, _first_child, _second, _parent_user = _family(app, admin_client, db)
    url = "/my/notifications/telegram" if web else "/api/v1/my/notifications/telegram/link"

    def link(password: str) -> Any:
        kw: dict[str, Any] = {"data" if web else "json": {"current_password": password}}
        return parent.post(url, follow_redirects=False, **kw)

    for _ in range(app.state.settings.login_max_attempts):
        assert link("Wrong-Horse-77").status_code in (400, 422)
    r = link(PASSWORD)
    assert r.status_code in (400, 422)
    assert ("Забагато" if web else "auth.login.locked") in r.text
    db.expire_all()
    assert not [p for p in db.scalars(select(NotificationPref)) if p.link_code]
