"""Notifications: the in-app notice before the automatic removal of deleted records, and
the recipient's right asked again right before sending, on every channel."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core import trash
from app.core.config import Settings
from app.core.events.bus import bus
from app.core.models import ChangeRequest, Role, UserClub
from app.core.trash import TrashPurgeSoon
from app.modules.notifications import delivery
from app.modules.notifications.messages import Rendered
from app.modules.notifications.models import Delivery, Notification, NotificationPref
from app.modules.notifications.rules import KIND_RESOURCES
from app.modules.notifications.settings import NotifySettings
from tests.api.conftest_b import disable_module, set_level
from tests.api.test_notifications import FakeBot, _deliveries, _live
from tests.api.test_trash_retention import _deleted_athlete, _job, _Mailer, _settle
from tests.conftest import Seed, add_user, club_day

TRASH_KIND = "trash_purge_soon"
CHAT = "555001"  # a made-up Telegram chat id


def _demote(db: Session, user_id: str, club_id: str) -> None:
    """An administrator made a coach (role and tier together)."""
    m = db.scalars(
        select(UserClub).where(UserClub.user_id == user_id, UserClub.club_id == club_id)
    ).one()
    m.set_club_role(Role.COACH.value)
    db.commit()


def _dispatch(db: Session) -> dict[str, int]:
    return delivery.dispatch(db, NotifySettings(_env_file=None), "dev")


def _inbox(db: Session, user_id: str, kind: str = TRASH_KIND) -> list[Notification]:
    db.expire_all()
    return list(
        db.scalars(
            select(Notification).where(Notification.user_id == user_id, Notification.kind == kind)
        )
    )


def _purge_soon(db: Session, seed: Seed, count: int = 3) -> TrashPurgeSoon:
    """Core's event as the daily job publishes it: delivered after the commit."""
    evt = TrashPurgeSoon(
        club_id=seed.club.id,
        count=count,
        days=trash.NOTICE_DAYS,
        purge_on=club_day() + timedelta(days=trash.NOTICE_DAYS),
    )
    bus.publish(db, evt)
    db.commit()
    return evt


# ---- the notice before the automatic removal -----------------------------------------------


def test_core_counts_the_notice_only_when_it_reaches_an_administrator(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    """The owner's rule: records go for good only after the administrators were told.
    A club without mail whose administrators get no in-app notice (the module is off,
    or they switched the channel off) has no notice at all: nothing is removed
    automatically and no notice is marked as given."""
    from app.core.context import Actor, ClubContext

    def service() -> trash.TrashService:
        actor = Actor(seed.admin.id, None, seed.club.id, Role.ADMIN)
        return trash.TrashService(db, ClubContext(seed.club.id, actor))

    assert trash.notice_reach(db, seed.club.id) == 1
    assert service().can_notify()

    db.add(NotificationPref(user_id=seed.admin.id, club_id=seed.club.id, channels=["email"]))
    db.commit()
    assert trash.notice_reach(db, seed.club.id) == 0
    assert service().notify_expiring() == 0  # nothing is said, nothing is marked

    db.execute(
        update(NotificationPref)
        .where(NotificationPref.user_id == seed.admin.id)
        .values(channels=["in_app"])
    )
    db.commit()
    assert trash.notice_reach(db, seed.club.id) == 1
    disable_module(admin_client, "notifications")
    assert trash.notice_reach(db, seed.club.id) == 0


def test_administrators_get_the_in_app_notice_once_per_event(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    other = add_user(db, seed.club, "admin2", "Admin2-pass-123", Role.ADMIN)
    db.commit()

    _purge_soon(db, seed)
    queued = _deliveries(db, kind=TRASH_KIND)
    assert sorted(d.recipient_user_id or "" for d in queued) == sorted([seed.admin.id, other.id])
    assert {d.channel for d in queued} == {"in_app"}
    # The same event again (a second subscription, a second worker): nothing more.
    _purge_soon(db, seed)
    assert len(_deliveries(db, kind=TRASH_KIND)) == 2

    assert _dispatch(db)["sent"] == 2
    (notice,) = _inbox(db, seed.admin.id)
    assert notice.title == "Видалені записи: скоро остаточне видалення"
    assert "3 видалені записи буде видалено назавжди" in notice.body
    assert "(через 7 днів)" in notice.body
    assert "«Видалені записи»" in notice.body
    assert notice.link == trash.PAGE
    assert len(_inbox(db, other.id)) == 1
    # A coach is never told: the records of the whole club are the administrators'.
    assert _inbox(db, seed.coach.id) == []
    assert _deliveries(db, recipient_user_id=seed.coach.id) == []


def test_the_notice_follows_the_choice_of_in_app_and_the_module_switch(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    db.add(NotificationPref(user_id=seed.admin.id, club_id=seed.club.id, channels=["email"]))
    db.commit()
    _purge_soon(db, seed)
    assert _deliveries(db, kind=TRASH_KIND) == []  # in-app switched off by the admin

    db.execute(
        update(NotificationPref)
        .where(NotificationPref.user_id == seed.admin.id)
        .values(channels=["in_app", "email"])
    )
    db.commit()
    disable_module(admin_client, "notifications")
    _purge_soon(db, seed, count=4)
    assert _deliveries(db, kind=TRASH_KIND) == []  # the module is off for the club


def test_a_notice_waiting_for_an_admin_who_is_one_no_more_is_not_shown(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    other = add_user(db, seed.club, "admin2", "Admin2-pass-123", Role.ADMIN)
    db.commit()
    _purge_soon(db, seed)
    _demote(db, other.id, seed.club.id)
    stats = _dispatch(db)
    assert (stats["sent"], stats["cancelled"]) == (1, 1)
    assert _inbox(db, other.id) == []
    (d,) = _deliveries(db, recipient_user_id=other.id)
    assert (d.status, d.last_error) == ("cancelled", "Access revoked")


def test_the_letter_still_goes_while_the_module_receives_the_event(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The daily job end to end: the letter to the administrators exactly as without a
    subscriber, and the in-app notice next to it."""
    monkeypatch.setattr(trash, "job_scheduled", lambda: True)
    mailer = _Mailer()
    monkeypatch.setattr(trash, "mailer_for", lambda *_a: mailer)
    _settle(db, seed.club.id)
    seed.admin.email = "admin@example.org"
    seed.coach.email = "coach@example.org"
    db.commit()
    for last in ("Сьомий", "Восьмий"):
        _deleted_athlete(admin_client, db, last, 83)  # 90 - 7

    _job(db, settings)
    ((to, subject, text),) = mailer.sent
    assert to == "admin@example.org"
    assert subject == "Видалені записи: скоро остаточне видалення"
    assert "2 записи буде видалено назавжди протягом 7 днів." in text
    (d,) = _deliveries(db, kind=TRASH_KIND)
    assert d.recipient_user_id == seed.admin.id
    _job(db, settings)  # the same day again: neither is said twice
    assert len(mailer.sent) == 1 and len(_deliveries(db, kind=TRASH_KIND)) == 1


# ---- the right, asked again right before sending ------------------------------------------


def _link_telegram(db: Session, user_id: str, club_id: str) -> None:
    db.add(
        NotificationPref(
            user_id=user_id, club_id=club_id, channels=["telegram"], telegram_chat_id=CHAT
        )
    )
    db.commit()


def _queue_for(
    db: Session, seed: Seed, user_id: str, role: Role, kind: str, *, link: str | None = None
) -> Delivery:
    d = delivery.queue(
        db,
        club_id=seed.club.id,
        kind=kind,
        recipient=delivery.Recipient("telegram", CHAT, user_id=user_id, role=role),
        rendered=Rendered(title="Підсумок", body="Разом: 1"),
        key=delivery.dedup_key(kind, user_id, link),
        path=link,
    )
    db.commit()
    assert d is not None
    return d


def _send(db: Session) -> tuple[FakeBot, dict[str, int]]:
    bot = FakeBot()
    s = _live(telegram_bot_token="123:SECRET")
    return bot, delivery.dispatch(db, s, "prod", channels={"telegram": bot.channel()})


def _status(db: Session, d: Delivery) -> tuple[str, str | None]:
    db.refresh(d)
    return d.status, d.last_error


def test_the_monthly_summary_kind_names_its_resource() -> None:
    assert KIND_RESOURCES["summary_monthly"] == ("summary",)


def test_a_coach_whose_reading_was_taken_away_gets_no_reminder_on_telegram(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    set_level(admin_client, seed, "athlete.core", "read")
    _link_telegram(db, seed.coach.id, seed.club.id)
    kept = _queue_for(db, seed, seed.coach.id, Role.COACH, "birthday")
    bot, stats = _send(db)
    assert stats["sent"] == 1 and len(bot.sent()) == 1
    assert _status(db, kept) == ("sent", None)

    later = _queue_for(db, seed, seed.coach.id, Role.COACH, "birthday", link="/athletes/x")
    set_level(admin_client, seed, "athlete.core", "none")  # taken away after queueing
    bot, stats = _send(db)
    assert bot.sent() == []
    assert (stats["sent"], stats["cancelled"]) == (0, 1)
    assert _status(db, later) == ("cancelled", "Access revoked")


def test_a_coach_whose_summary_reading_was_taken_away_gets_no_monthly_letter_on_telegram(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    set_level(admin_client, seed, "summary", "read")
    _link_telegram(db, seed.coach.id, seed.club.id)
    d = _queue_for(db, seed, seed.coach.id, Role.COACH, "summary_monthly")
    set_level(admin_client, seed, "summary", "none")  # taken away after queueing
    bot, _stats = _send(db)
    assert bot.sent() == []
    assert _status(db, d) == ("cancelled", "Access revoked")

    # An administrator still gets it.
    admin_copy = _queue_for(db, seed, seed.admin.id, Role.ADMIN, "summary_monthly")
    bot, _stats = _send(db)
    assert len(bot.sent()) == 1
    assert _status(db, admin_copy) == ("sent", None)


def _option(admin: TestClient, key: str, value: object) -> None:
    r = admin.put("/api/v1/admin/options", json={"key": key, "value": value})
    assert r.status_code == 200, r.text


def test_the_monthly_letter_follows_the_club_choice_of_recipients_at_send_time(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    set_level(admin_client, seed, "summary", "read")
    _option(admin_client, "summary.recipients", "admins_coaches")
    _link_telegram(db, seed.coach.id, seed.club.id)
    first = _queue_for(db, seed, seed.coach.id, Role.COACH, "summary_monthly")
    bot, _stats = _send(db)
    assert len(bot.sent()) == 1
    assert _status(db, first) == ("sent", None)

    later = _queue_for(db, seed, seed.coach.id, Role.COACH, "summary_monthly", link="/summary")
    _option(admin_client, "summary.recipients", "admins")  # coaches dropped after queueing
    bot, _stats = _send(db)
    assert bot.sent() == []
    assert _status(db, later) == ("cancelled", "Access revoked")


def test_a_failing_section_of_the_letter_does_not_stop_the_queue(
    admin_client: TestClient, seed: Seed, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.modules.summary.service import SummaryService

    def broken(*_: Any, **__: Any) -> None:
        raise ZeroDivisionError

    set_level(admin_client, seed, "athlete.core", "read")
    _link_telegram(db, seed.coach.id, seed.club.id)
    d = _queue_for(
        db, seed, seed.admin.id, Role.ADMIN, "summary_monthly", link="/summary?month=2026-02"
    )
    d.body = "Спортсмени\n- Активні: 1"
    db.commit()
    later = _queue_for(db, seed, seed.coach.id, Role.COACH, "birthday")
    monkeypatch.setattr(SummaryService, "build", broken)
    bot, stats = _send(db)
    assert len(bot.sent()) == 1 and (stats["sent"], stats["failed"]) == (1, 1)
    assert _status(db, later) == ("sent", None)
    assert _status(db, d) == ("failed", "Internal error (ZeroDivisionError)")
    assert d.attempts == 1 and d.next_attempt_at is not None  # tried again later


def test_an_administrators_notice_waits_for_nobody_who_is_no_longer_one(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    other = add_user(db, seed.club, "admin2", "Admin2-pass-123", Role.ADMIN)
    db.commit()
    d = _queue_for(db, seed, other.id, Role.ADMIN, "storage_low")
    _demote(db, other.id, seed.club.id)
    bot, _stats = _send(db)
    assert bot.sent() == []
    assert _status(db, d) == ("cancelled", "Access revoked")


def _change_request(db: Session, seed: Seed, **kw: Any) -> ChangeRequest:
    cr = ChangeRequest(
        club_id=seed.club.id,
        entity_type="athlete",
        entity_id=None,
        action="update",
        payload={"phone": "x"},
        before={},
        requested_by=None,
        **kw,
    )
    db.add(cr)
    db.commit()
    return cr


def test_a_change_request_notice_goes_only_to_who_may_still_decide_it(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    cr = _change_request(db, seed, decide_permission=None)  # administrators only
    to_admin = _queue_for(
        db, seed, seed.admin.id, Role.ADMIN, "change_request", link=f"/changes/{cr.id}"
    )
    to_coach = _queue_for(
        db, seed, seed.coach.id, Role.COACH, "change_request", link=f"/changes/{cr.id}"
    )
    gone = _queue_for(db, seed, seed.admin.id, Role.ADMIN, "change_request", link="/changes/none")
    _send(db)
    assert _status(db, to_admin) == ("sent", None)
    assert _status(db, to_coach) == ("cancelled", "Access revoked")
    assert _status(db, gone) == ("cancelled", "Access revoked")
