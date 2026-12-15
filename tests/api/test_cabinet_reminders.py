"""Reminders for the personal cabinets (B25): the page, who is told about what, the
events, consent, quiet hours, the daily cap, and what stays closed. Real ``Delivery``
rows are asserted: who, channel, link and text."""

from __future__ import annotations

import time as clock
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.i18n import get_translator
from app.core.models import Role, User, UserClub
from app.modules.athletes.models import Athlete
from app.modules.notifications import cabinet, delivery
from app.modules.notifications.models import Delivery, NotificationPref, ReminderRule
from app.modules.notifications.settings import NotifySettings
from app.modules.notifications.telegram import TelegramUpdate
from app.modules.portal.models import PortalLink
from tests.api.conftest_b import club, disable_module
from tests.api.test_portal import _athlete, _born, _invite, _join, _link
from tests.conftest import Seed

TZ = ZoneInfo("Europe/Kyiv")
TODAY = date.today()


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
    code = c.post("/api/v1/my/notifications/telegram/link").json()["code"]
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
    assert all(d.link == "/my" for d in mine)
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
    for text in ("Відповідь клубу про форму", "І ще одне"):
        r = admin_client.post(f"/api/v1/messages/threads/{first}", json={"body": text})
        assert r.status_code == 201, r.text
    told = _mine(db, user, kind="my.club_reply")
    assert len(told) == 1  # two answers within ten minutes: one notice
    d = told[0]
    assert d.link == f"/my/messages?a={first}" and d.athlete_id == first
    assert "форму" not in d.title + d.body and d.title.startswith("Оля:")
    assert _mine(db, stranger) == []
    # The account's own message tells the staff, not itself.
    r = parent.post(f"/api/v1/my/athletes/{first}/messages", json={"body": "Дякую"})
    assert r.status_code in (200, 201), r.text
    assert len(_mine(db, user, kind="my.club_reply")) == 1
    del kid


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
    assert _scan(db) == 0
    assert _mine(db, user) == []
    del parent


# ---- T13: no other athlete, no staff page -------------------------------------------------------


def test_t13_texts_name_only_the_own_athlete_and_link_to_the_cabinet(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    parent, first, second, user = _family(app, admin_client, db)
    _o, kid, stranger = _other_family(app, admin_client, db)
    plan = _plan(admin_client)
    for a in (first, second, kid):
        _membership(admin_client, plan, a, TODAY - timedelta(days=27), TODAY + timedelta(days=3))
    _rule(db, seed)
    _rule(db, seed, kind="custom", custom_text="Збори батьків", custom_date=TODAY, days_before=0)
    admin_client.post(f"/api/v1/messages/threads/{kid}", json={"body": "Чужинцю"})
    admin_client.post(
        "/api/v1/messages/announcements", json={"title": "Т", "body": "Т", "target": "all"}
    )
    _scan(db)
    delivery.dispatch(db, _settings(), "dev", timezone="Europe/Kyiv", now=_now("10:05"))
    for owner, foreign in ((user, ("Чужинець", "Чужий")), (stranger, ("Оля", "Петро", "Перша"))):
        for d in _mine(db, owner):
            text = d.title + d.body
            assert not any(name in text for name in foreign), text
            assert d.link is None or d.link.startswith("/my"), d.link
            assert d.link is None or "/athletes/" not in d.link
    notices = parent.get("/api/v1/my/notifications").json()
    assert notices and all((n["link"] or "/my").startswith("/my") for n in notices)
    assert "Збори батьків" in parent.get("/my/notifications").text
