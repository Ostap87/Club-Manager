"""One-time codes that connect a Telegram chat: their form, how a typed one is read, the
answers to a code nobody knows, and what is kept from a chat linked to nobody."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.modules.notifications import delivery
from app.modules.notifications.codes import MAX_TRIES, CodeTries, new_code, read_code
from app.modules.notifications.models import NotificationPref
from app.modules.notifications.settings import NotifySettings
from app.modules.telegram_hub.models import TgConversation, TgLinkCode, TgMessage
from app.modules.telegram_hub.updates import UNLINKED_PER_DAY
from tests.api.conftest_b import athlete
from tests.api.test_telegram_hub import (
    FAKE_TOKEN,
    FakeTelegram,
    private,
    run,
    tg,  # noqa: F401
)
from tests.conftest import COACH_PASSWORD, Seed

CODE = re.compile(r"[A-Z2-7]{16}")


@pytest.fixture
def bot(tg: FakeTelegram) -> Iterator[FakeTelegram]:  # noqa: F811
    yield tg


def poll(db: Session, bot: FakeTelegram, now: datetime | None = None) -> int:
    s = NotifySettings(dry_run=False, _env_file=None, telegram_bot_token=FAKE_TOKEN)  # type: ignore[call-arg]
    db.expire_all()
    return delivery.telegram_poll(db, s, bot.channel(), now=now)


def own_code(client: TestClient) -> str:
    r = client.post(
        "/api/v1/notifications/telegram/link", json={"current_password": COACH_PASSWORD}
    )
    return str(r.json()["code"])


def hub_code(client: TestClient, athlete_id: str) -> str:
    r = client.post(
        "/api/v1/telegram/link-codes", json={"entity_type": "guardian", "entity_id": athlete_id}
    )
    return str(r.json()["code"])


def told(bot: FakeTelegram, chat: int) -> list[str]:
    return [b["text"] for b in bot.sent() if int(b["chat_id"]) == chat]


# ---- the form of a code ----------------------------------------------------------------


def test_codes_are_long_and_fit_their_columns(
    admin_client: TestClient, coach_client: TestClient, db: Session
) -> None:
    own, hub = own_code(coach_client), hub_code(admin_client, athlete(admin_client, "Коваль", None))
    assert CODE.fullmatch(own) and CODE.fullmatch(hub)
    assert len({new_code() for _ in range(500)}) == 500
    for column in (NotificationPref.link_code, TgLinkCode.code):
        assert column.type.length >= 16  # type: ignore[attr-defined]


def test_a_typed_code_is_read_as_shown_or_in_small_letters() -> None:
    assert read_code("abcd-efgh-ijkl-mno2") == "ABCDEFGHIJKLMNO2"
    assert read_code("ABCD EFGH IJKL MNO2") == "ABCDEFGHIJKLMNO2"
    assert read_code("ABCD-EFGH-1JKL-MN02") == "ABCDEFGHIJKLMNO2"  # 1 for I, 0 for O
    assert read_code("t1a2b3c40") == "T1A2B3C40"  # an earlier code keeps its digits


def test_both_kinds_of_codes_connect_when_typed(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session, bot: FakeTelegram
) -> None:
    aid = athlete(admin_client, "Коваль", None)
    own, hub = own_code(coach_client), hub_code(admin_client, aid)
    typed = "-".join(hub[i : i + 4] for i in range(0, 16, 4)).lower()
    bot.updates = [private(1, 71, f"/start {own.lower()}"), private(2, 72, f"/start {typed}")]
    assert poll(db, bot) == 1
    pref = db.scalars(select(NotificationPref).where(NotificationPref.telegram_chat_id == "71"))
    assert pref.one().user_id == seed.coach.id
    conv = db.scalars(select(TgConversation).where(TgConversation.chat_id == "72")).one()
    assert (conv.entity_type, conv.entity_id) == ("guardian", aid)


def test_codes_made_before_the_update_still_connect(
    admin_client: TestClient, seed: Seed, db: Session, bot: FakeTelegram
) -> None:
    aid = athlete(admin_client, "Коваль", None)
    soon = utcnow() + timedelta(minutes=10)
    db.add(
        NotificationPref(
            user_id=seed.coach.id,
            club_id=seed.club.id,
            link_code="1A0B8C4D",
            link_code_expires_at=soon,
        )
    )
    db.add(
        TgLinkCode(
            club_id=seed.club.id,
            code="T1A0B8C4D",
            entity_type="athlete",
            entity_id=aid,
            expires_at=soon,
        )
    )
    db.commit()
    bot.updates = [private(1, 71, "/start 1a0b8c4d"), private(2, 72, "/start T1A0B8C4D")]
    assert poll(db, bot) == 1
    conv = db.scalars(select(TgConversation).where(TgConversation.chat_id == "72")).one()
    assert conv.entity_id == aid


# ---- codes nobody knows ----------------------------------------------------------------


def test_unknown_used_and_expired_codes_get_the_same_answer(
    admin_client: TestClient, coach_client: TestClient, db: Session, bot: FakeTelegram
) -> None:
    aid = athlete(admin_client, "Коваль", None)
    used = hub_code(admin_client, aid)
    bot.updates = [private(1, 70, f"/start {used}")]
    poll(db, bot)
    own, hub = own_code(coach_client), hub_code(admin_client, aid)
    bot.updates = [
        private(2, 71, "/start WRONG"),
        private(3, 72, f"/start {used}"),
        private(4, 73, f"/start {own}"),
        private(5, 74, f"/start {hub}"),
    ]
    assert poll(db, bot, utcnow() + timedelta(days=60)) == 0
    answers = [told(bot, chat) for chat in (71, 72, 73, 74)]
    assert all(len(a) == 1 for a in answers)
    assert len({a[0] for a in answers}) == 1 and "недійсний" in answers[0][0]


def test_a_group_gets_the_same_answer_to_any_code(
    coach_client: TestClient, db: Session, bot: FakeTelegram
) -> None:
    code = own_code(coach_client)

    def said(n: int, chat: int, text: str) -> dict[str, object]:
        return {
            "update_id": n,
            "message": {"message_id": n, "chat": {"id": chat, "type": "group"}, "text": text},
        }

    bot.updates = [said(1, -71, f"/start {code}"), said(2, -72, "/start WRONG")]
    assert poll(db, bot) == 0
    assert told(bot, -71) == told(bot, -72) and "особистому" in told(bot, -71)[0]


def test_after_several_unknown_codes_the_chat_waits(
    coach_client: TestClient, seed: Seed, db: Session, bot: FakeTelegram
) -> None:
    now = utcnow()
    code = own_code(coach_client)
    wrong = [private(n, 71, f"/start WRONG{n}") for n in range(1, MAX_TRIES + 4)]
    bot.updates = [*wrong, private(90, 71, f"/start {code}"), private(91, 71, "Добрий день")]
    assert poll(db, bot, now) == 0  # a right code is not looked up either
    answers = told(bot, 71)
    assert len(answers) == MAX_TRIES  # nothing after the last one
    assert "10 хвилин" in answers[-1] and "10 хвилин" not in answers[-2]
    # An ordinary message still arrives, and another chat is not concerned.
    assert db.scalar(select(func.count()).select_from(TgMessage)) == 1
    bot.updates = [private(92, 72, "/start WRONG")]
    poll(db, bot, now)
    assert "недійсний" in told(bot, 72)[0]
    # After the pause the chat may try again.
    db.scalars(select(NotificationPref)).one().link_code_expires_at = now + timedelta(hours=3)
    db.commit()
    bot.updates = [private(93, 71, f"/start {code}")]
    assert poll(db, bot, now + timedelta(minutes=11)) == 1


def test_tries_are_forgotten_and_the_memory_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.modules.notifications.codes.MAX_CHATS", 3)
    now, tries = utcnow(), CodeTries()
    for _ in range(MAX_TRIES - 1):
        assert not tries.wrong(1, now)
    later = now + timedelta(minutes=61)
    assert not tries.wrong(1, later) and not tries.paused(1, later)
    for chat in range(2, 10):
        tries.wrong(chat, later)
    assert len(tries._chats) == 3


# ---- chats linked to nobody ------------------------------------------------------------


def test_a_file_of_an_unlinked_chat_waits_until_the_chat_is_linked(
    admin_client: TestClient, seed: Seed, db: Session, bot: FakeTelegram
) -> None:
    bot.files["f1"] = b"%PDF one"
    document = {"file_id": "f1", "file_name": "довідка.pdf", "file_size": 10}
    bot.updates = [private(1, 71, "", document=document)]
    poll(db, bot)
    assert run(db)["media"] == 0 and "getFile" not in bot.methods()
    conv = db.scalars(select(TgConversation)).one()
    page = admin_client.get(f"/telegram?c={conv.id}").text
    assert "довідка.pdf" in page and "надіслано; завантажиться" in page

    aid = athlete(admin_client, "Коваль", None)
    bot.updates = [private(2, 71, f"/start {hub_code(admin_client, aid)}")]
    poll(db, bot)
    assert run(db)["media"] == 1
    assert db.scalars(select(TgMessage)).one().media_state == "stored"


def test_an_unlinked_chat_has_a_daily_number_of_messages(
    admin_client: TestClient, db: Session, bot: FakeTelegram
) -> None:
    now = utcnow()
    many = UNLINKED_PER_DAY + 5

    def stored() -> int:
        return int(db.scalar(select(func.count()).select_from(TgMessage)) or 0)

    bot.updates = [private(n, 71, f"m{n}") for n in range(1, many + 1)]
    poll(db, bot, now)
    conv = db.scalars(select(TgConversation)).one()
    assert stored() == conv.unread == UNLINKED_PER_DAY
    assert conv.last_text == f"m{UNLINKED_PER_DAY}"
    assert len(told(bot, 71)) == 1 and "збережено" in told(bot, 71)[0]
    # Room again for one, while the chat is still told only once a day.
    old = db.scalars(select(TgMessage).order_by(TgMessage.created_at)).first()
    assert old is not None
    old.created_at = now - timedelta(hours=30)
    db.commit()
    bot.updates = [private(90, 71, "one more"), private(91, 71, "dropped")]
    poll(db, bot, now + timedelta(minutes=5))
    assert stored() == UNLINKED_PER_DAY + 1 and len(told(bot, 71)) == 1
    bot.updates = [private(100, 71, "tomorrow")]
    poll(db, bot, now + timedelta(hours=25))
    assert stored() == UNLINKED_PER_DAY + 2

    # A linked chat has no such limit.
    aid = athlete(admin_client, "Коваль", None)
    db.scalars(select(TgConversation)).one().entity_type = "guardian"
    db.scalars(select(TgConversation)).one().entity_id = aid
    db.commit()
    bot.updates = [private(200 + n, 71, f"l{n}") for n in range(many)]
    poll(db, bot, now + timedelta(hours=26))
    assert stored() == UNLINKED_PER_DAY + 2 + many
