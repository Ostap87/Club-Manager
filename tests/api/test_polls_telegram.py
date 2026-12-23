"""Polls in Telegram when something goes wrong: a connection that breaks, a chat that is
not the person's any more, a busy database, a record deleted for good."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.models import User
from app.modules.athletes.models import Athlete
from app.modules.notifications.models import NotificationPref
from app.modules.polls import telegram
from app.modules.polls.models import Poll, PollAnswer, PollChannel, PollMessage, PollRecipient
from app.modules.polls.voting import cast_vote
from app.modules.portal.models import PortalLink
from app.modules.telegram_hub.models import TgConversation
from tests.api.broadcast_helpers import Post, account, person
from tests.api.polls_helpers import (
    PollBot,
    ask,
    ask_in_chat,
    read_updates,
    results,
    tick,
    totals,
)
from tests.api.test_polls import _expire, _one
from tests.api.test_portal import _born
from tests.conftest import Seed


def test_athlete_deleted_for_good_does_not_stop_the_polls(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    gone, _ = _one(app, db, seed, "Видалений", "7401")
    a, _c = _one(app, db, seed, "Наступний", "7402")
    first = ask(admin_client, [gone, a])
    db.execute(delete(Athlete).where(Athlete.id == gone))
    db.commit()
    second = ask(admin_client, [a])
    Post(db).run()
    bot = PollBot()
    tick(db, bot)
    assert [p["chat_id"] for p in bot.sent("sendPoll")] == ["7402", "7402"]
    assert results(admin_client, first)["invited"] == 1
    _expire(db, first)
    tick(db, bot)
    states = {p.id: p.status for p in db.scalars(select(Poll))}
    assert states == {first: "closed", second: "open"}


def test_broken_poll_does_not_stop_the_next_one(
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, _c = _one(app, db, seed)
    broken, fine = ask(admin_client, [a]), ask(admin_client, [a])
    Post(db).run()
    plan = telegram._plan

    def failing(session: Session, poll: Poll) -> Any:
        if poll.id == broken:
            raise RuntimeError("broken")
        return plan(session, poll)

    monkeypatch.setattr(telegram, "_plan", failing)
    tick(db, PollBot())
    assert db.scalars(select(PollMessage.poll_id)).all() == [fine]


def test_native_poll_without_an_answer_from_telegram_is_not_sent_again(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The poll may be in the chat: a second copy would confuse, and the first answer
    tells which poll it was."""
    a, _c = _one(app, db, seed)
    bot = PollBot()
    bot.refuse["sendPoll"] = httpx.ReadTimeout
    poll = ask_in_chat(admin_client, db, bot, [a])
    del bot.refuse["sendPoll"]
    tick(db, bot)
    assert len(bot.sent("sendPoll")) == 1
    bot.answers("tg-lost", 9999, 0)  # a stranger does not claim it
    bot.answers("tg-lost", 7001, 1)
    bot.answers("tg-lost", 7001, 2)
    read_updates(db, bot)
    assert totals(admin_client, poll) == [(0, 0, 0), (0, 0, 0), (0, 1, 1)]


def test_old_lost_poll_does_not_hide_a_new_one(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a, _c = _one(app, db, seed)
    bot = PollBot()
    bot.refuse["sendPoll"] = httpx.ReadTimeout
    old = ask_in_chat(admin_client, db, bot, [a])
    assert admin_client.post(f"/api/v1/polls/{old}/close").status_code == 200
    new = ask_in_chat(admin_client, db, bot, [a])
    bot.answers("tg-new", 7001, 1)
    read_updates(db, bot)
    assert (results(admin_client, old)["voted"], results(admin_client, new)["voted"]) == (0, 1)


def test_message_with_buttons_is_not_repeated_without_end(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    ids = [_one(app, db, seed, f"Кнопковий{i}", f"745{i}")[0] for i in (1, 2)]
    bot = PollBot()
    bot.refuse["sendMessage"] = httpx.ReadTimeout
    poll = ask_in_chat(admin_client, db, bot, ids, anonymous=True)
    # The first has got it and presses: no more copies, and the buttons go.
    row = db.scalars(select(PollMessage).where(PollMessage.athlete_id == ids[0])).one()
    bot.presses(f"poll:{row.id}:0", row.chat_id, 77)
    read_updates(db, bot)
    assert bot.sent("editMessageText")[0]["message_id"] == 77
    for _ in range(5):
        tick(db, bot)
    copies = [m["chat_id"] for m in bot.sent("sendMessage") if "reply_markup" in m]
    assert (copies.count("7451"), copies.count("7452")) == (1, 3)
    assert results(admin_client, poll)["voted"] == 1


def test_poll_that_never_left_is_sent_again(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a, _c = _one(app, db, seed)
    bot = PollBot()
    bot.refuse["sendPoll"] = httpx.ConnectError
    ask_in_chat(admin_client, db, bot, [a])
    del bot.refuse["sendPoll"]
    tick(db, bot)
    tick(db, bot)
    assert len(bot.sent("sendPoll")) == 2


def test_job_cut_off_while_sending(
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, _c = _one(app, db, seed)
    b, _d = _one(app, db, seed, "Друга", "7002")
    named, anonymous = ask(admin_client, [a]), ask(admin_client, [b], anonymous=True)
    Post(db).run()

    def killed(*_: Any) -> bool:
        raise RuntimeError("the server stopped")

    with monkeypatch.context() as m:
        m.setattr(telegram, "_send", killed)
        tick(db, PollBot())
    bot = PollBot()
    tick(db, bot)
    # A press names its message, so a second one with buttons does no harm.
    assert bot.sent("sendPoll") == [] and len(bot.sent("sendMessage")) == 1
    assert {named, anonymous} == set(db.scalars(select(PollMessage.poll_id)))


# ---- whose chat it is today ------------------------------------------------------------------


def test_chat_unlinked_since_cannot_answer(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    ids = [_one(app, db, seed, f"Відв'язаний{i}", f"74{i}0")[0] for i in (1, 2)]
    bot = PollBot()
    named = ask_in_chat(admin_client, db, bot, ids[:1])
    anonymous = ask_in_chat(admin_client, db, bot, ids[1:], anonymous=True)
    db.execute(update(NotificationPref).values(telegram_chat_id=None))
    db.commit()
    bot.answers(bot.poll_id(), 7410, 0)
    row = db.scalar(select(PollMessage.id).where(PollMessage.poll_id == anonymous))
    bot.presses(f"poll:{row}:0", 7420)
    read_updates(db, bot)
    assert results(admin_client, named)["voted"] == 0
    assert results(admin_client, anonymous)["voted"] == 0
    assert "адресоване не вам" in bot.sent("answerCallbackQuery")[0]["text"]


@pytest.mark.parametrize("change", ["access", "account", "adult"])
def test_parent_whose_access_has_ended_cannot_answer(
    admin_client: TestClient, db: Session, seed: Seed, change: str
) -> None:
    a = person(db, seed, "Підліток", years=16)
    account(db, seed, "parent", a, relation="parent", chat="7430")
    bot = PollBot()
    poll = ask_in_chat(admin_client, db, bot, [a])
    bot.answers(bot.poll_id(), 7430, 0)
    read_updates(db, bot)
    assert results(admin_client, poll)["voted"] == 1
    if change == "access":
        db.execute(delete(PortalLink).where(PortalLink.athlete_id == a))
    elif change == "account":
        db.execute(update(User).where(User.username == "parent").values(is_active=False))
    else:
        db.execute(update(Athlete).where(Athlete.id == a).values(birth_date=_born(19)))
    db.commit()
    bot.answers(bot.poll_id(), 7430, 1)
    read_updates(db, bot)
    assert totals(admin_client, poll)[:2] == [(0, 1, 1), (0, 0, 0)]


def test_chat_that_said_stop_gets_no_poll(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Стоп", chat="7440")
    ask(admin_client, [a])
    Post(db).run()
    db.execute(update(TgConversation).values(opted_out=True))
    db.commit()
    bot = PollBot()
    tick(db, bot)
    assert bot.calls == []


# ---- the database ------------------------------------------------------------------------------


def test_busy_database_does_not_lose_the_answer(
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, _c = _one(app, db, seed)
    bot = PollBot()
    poll = ask_in_chat(admin_client, db, bot, [a])
    tries: list[int] = []

    def busy(*args: Any, **kw: Any) -> None:
        tries.append(1)
        if len(tries) == 1:
            raise OperationalError("BEGIN IMMEDIATE", {}, Exception("database is locked"))
        cast_vote(*args, **kw)

    monkeypatch.setattr(telegram, "cast_vote", busy)
    bot.answers(bot.poll_id(), 7001, 2)
    read_updates(db, bot)
    assert len(tries) == 2 and totals(admin_client, poll)[2] == (0, 1, 1)


@pytest.mark.parametrize("anonymous", [False, True])
def test_two_answers_at_the_same_moment_are_one(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, anonymous: bool
) -> None:
    a, _c = _one(app, db, seed)
    poll = ask(admin_client, [a], anonymous=anonymous)
    db.commit()

    def answer(n: int) -> bool:
        with get_db().session() as session:
            row = session.get_one(Poll, poll)
            channel = PollChannel.CABINET if n % 2 else PollChannel.TELEGRAM
            try:
                cast_vote(session, row, a, [n % 3], channel)
                session.commit()
            except telegram.ValidationFailed:
                session.rollback()
                return False
            return True

    with ThreadPoolExecutor(4) as pool:
        done = list(pool.map(answer, range(8)))
    db.expire_all()
    assert done.count(True) == (1 if anonymous else 8)
    assert results(admin_client, poll)["voted"] == 1
    assert len(db.scalars(select(PollAnswer)).all()) == (0 if anonymous else 1)
    assert db.scalars(select(PollRecipient.answered)).all() == [anonymous]
