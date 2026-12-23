"""Shared helpers of the broadcast tests: people with chosen channels, and the queue run
by hand. Telegram and mail are stand-ins: nothing leaves the test."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.auth.passwords import hash_password
from app.core.db import utcnow
from app.core.models import Role, User, UserClub
from app.modules.athletes.models import Athlete, AthleteParent
from app.modules.broadcast import engine
from app.modules.broadcast.models import Broadcast, BroadcastRecipient
from app.modules.notifications import delivery
from app.modules.notifications.channels import EmailChannel, InAppChannel
from app.modules.notifications.models import Delivery, NotificationPref
from app.modules.notifications.settings import NotifySettings
from app.modules.portal.models import PortalLink
from app.modules.telegram_hub.models import TgConversation
from tests.api.test_notifications import FakeBot, FakeSMTP, _smtp
from tests.api.test_portal import _born
from tests.conftest import Seed

API = "/api/v1/broadcasts"
TZ = ZoneInfo("Europe/Kyiv")
ADULT = 25


def notify_settings(**kw: Any) -> NotifySettings:
    # No quiet hours: the tests run at any time of day.
    values = {"quiet_from": "00:00", "quiet_until": "00:00", **kw}
    return NotifySettings(_env_file=None, **values)  # type: ignore[call-arg]


def person(
    db: Session,
    seed: Seed,
    last: str,
    *,
    years: int = ADULT,
    email: str | None = None,
    chat: str | None = None,
    member_club: str | None = None,
    parents: tuple[tuple[str, str | None], ...] = (),
    born: date | None = None,
) -> str:
    """An athlete with these ways to be reached. ``parents``: (name, e-mail)."""
    a = Athlete(
        club_id=seed.club.id,
        last_name=last,
        first_name="Тест",
        birth_date=born or _born(years),
        email=email,
        member_club_id=member_club,
    )
    a.parent_rows = [
        AthleteParent(club_id=seed.club.id, name=name, email=mail, position=n)
        for n, (name, mail) in enumerate(parents)
    ]
    db.add(a)
    db.flush()
    if chat:
        db.add(
            TgConversation(
                club_id=seed.club.id, chat_id=chat, name=last, entity_type="athlete", entity_id=a.id
            )
        )
    db.commit()
    return a.id


def account(
    db: Session,
    seed: Seed,
    username: str,
    *athlete_ids: str,
    relation: str = "self",
    email: str | None = None,
    chat: str | None = None,
    letters: bool = False,
) -> str:
    """An account of the cabinet with access to these athletes."""
    user = User(
        username=username,
        display_name=username.title(),
        password_hash=hash_password("Long-Enough-Pass-2026"),
        email=email,
    )
    db.add(user)
    db.flush()
    db.add(UserClub(user_id=user.id, club_id=seed.club.id, role=Role.ATHLETE.value))
    for athlete_id in athlete_ids:
        db.add(
            PortalLink(
                club_id=seed.club.id, user_id=user.id, athlete_id=athlete_id, relation=relation
            )
        )
    if chat or letters:
        wanted = ["telegram"] * bool(chat) + ["email"] * letters
        db.add(
            NotificationPref(
                user_id=user.id, club_id=seed.club.id, telegram_chat_id=chat, channels=wanted
            )
        )
    db.commit()
    return user.id


def body(ids: list[str] | None = None, **over: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "title": "Збори",
        "text": "Чекаємо на зборах.",
        "selection": {"athletes": ids or []},
        **over,
    }
    return values


def draft(client: TestClient, ids: list[str] | None = None, **over: Any) -> str:
    r = client.post(API, json=body(ids, **over))
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def preview(client: TestClient, broadcast_id: str) -> dict[str, Any]:
    r = client.get(f"{API}/{broadcast_id}/preview")
    assert r.status_code == 200, r.text
    return dict(r.json())


def confirm(client: TestClient, broadcast_id: str, expect: int = 200) -> dict[str, Any]:
    seen = preview(client, broadcast_id)
    r = client.post(f"{API}/{broadcast_id}/confirm", json={"fingerprint": seen["fingerprint"]})
    assert r.status_code == expect, r.text
    return dict(r.json())


def send(client: TestClient, ids: list[str], **over: Any) -> str:
    broadcast_id = draft(client, ids, **over)
    confirm(client, broadcast_id)
    return broadcast_id


def at(moment: datetime) -> str:
    """A moment as the window takes it: the wall clock of the club."""
    return moment.astimezone(TZ).strftime("%Y-%m-%dT%H:%M")


class Post:
    """The queue with a fake bot and a fake mail server."""

    def __init__(self, db: Session, mail_error: Exception | None = None) -> None:
        self.db = db
        self.bot = FakeBot()
        FakeSMTP.instances.clear()
        self.mail_error = mail_error

    def dispatch(self, now: datetime | None = None, **kw: Any) -> dict[str, int]:
        settings = notify_settings(smtp_host="mail.test", smtp_from="club@example.com", **kw)
        stats = delivery.dispatch(
            self.db,
            settings,
            "production",
            now=now,
            channels={
                "in_app": InAppChannel(self.db),
                "telegram": self.bot.channel(),
                "email": EmailChannel(settings, smtp_factory=_smtp(self.mail_error)),
            },
        )
        self.db.expire_all()
        return stats

    def run(self, now: datetime | None = None, **kw: Any) -> dict[str, int]:
        """One round: the queue, then the job of the broadcasts."""
        stats = self.dispatch(now, **kw)
        job(self.db, now)
        return stats

    def letters(self) -> list[str]:
        """Who got a letter."""
        return sorted(str(m["To"]) for s in FakeSMTP.instances for m in s.messages)

    def chats(self) -> list[str]:
        return sorted(str(m["chat_id"]) for m in self.bot.sent())


def job(db: Session, now: datetime | None = None) -> None:
    engine.run(db, now)
    db.expire_all()


def recipients(db: Session, broadcast_id: str) -> list[BroadcastRecipient]:
    db.expire_all()
    return list(
        db.scalars(
            select(BroadcastRecipient)
            .where(BroadcastRecipient.broadcast_id == broadcast_id)
            .order_by(BroadcastRecipient.id)
        )
    )


def deliveries(db: Session) -> list[Delivery]:
    db.expire_all()
    return list(
        db.scalars(select(Delivery).where(Delivery.kind.in_(engine.KINDS)).order_by(Delivery.id))
    )


def stored(db: Session, broadcast_id: str) -> Broadcast:
    db.expire_all()
    b = db.get(Broadcast, broadcast_id)
    assert b is not None
    return b


def later(hours: float) -> datetime:
    return utcnow().astimezone(UTC) + timedelta(hours=hours)
