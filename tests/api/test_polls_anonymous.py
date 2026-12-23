"""An anonymous poll: one vote per athlete across the channels, and no trace of who chose
what: not on the pages, in the API, the CSV, the change log or the database."""

from __future__ import annotations

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.models import AuditLog
from app.modules.polls.models import PollAnswer, PollMessage, PollRecipient, PollTally
from tests.api.broadcast_helpers import Post
from tests.api.polls_helpers import (
    PollBot,
    ask,
    ask_in_chat,
    read_updates,
    results,
    tick,
    totals,
    vote,
)
from tests.api.test_polls import _expire, _one
from tests.conftest import Seed


def _people(
    app: FastAPI, db: Session, seed: Seed, n: int
) -> tuple[list[str], list[TestClient], list[str]]:
    chats = [str(7300 + i) for i in range(n)]
    found = [_one(app, db, seed, f"Таємний{i}", chat) for i, chat in enumerate(chats)]
    return [a for a, _ in found], [c for _, c in found], chats


def _button(db: Session, athlete_id: str, position: int) -> str:
    row = db.scalar(select(PollMessage.id).where(PollMessage.athlete_id == athlete_id))
    return f"poll:{row}:{position}"


def test_one_vote_across_the_channels(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    ids, clients, chats = _people(app, db, seed, 4)
    bot = PollBot()
    poll = ask_in_chat(admin_client, db, bot, ids, anonymous=True)
    # Not a native poll: a message with a button per option.
    assert bot.sent("sendPoll") == [] and len(bot.sent("sendMessage")) == 4
    buttons = bot.sent("sendMessage")[0]["reply_markup"]["inline_keyboard"]
    assert len(buttons) == 3
    assert all(len(b["callback_data"].encode()) <= 64 for row in buttons for b in row)

    # Telegram first, then the cabinet; and the other way round; and twice in Telegram.
    bot.presses(_button(db, ids[0], 1), chats[0])
    read_updates(db, bot)
    r = vote(clients[0], ids[0], poll, 2, expect=422)
    assert r["errors"] == {"choices": "polls.error.voted"}
    vote(clients[1], ids[1], poll, 0)
    bot.presses(_button(db, ids[1], 2), chats[1])
    bot.presses(_button(db, ids[2], 1), chats[2])
    bot.presses(_button(db, ids[2], 2), chats[2])
    bot.presses(_button(db, ids[3], 1), 9999)  # not the person of that chat
    bot.presses("poll:unknown:0", chats[3])
    bot.presses("other:button", chats[3])
    read_updates(db, bot)
    assert results(admin_client, poll)["voted"] == 3
    vote(clients[3], ids[3], poll, 1)

    _expire(db, poll)
    # 2 votes in the cabinet: too few to show which channel they came from.
    assert totals(admin_client, poll) == [(None, None, 1), (None, None, 3), (None, None, 0)]


def test_the_message_says_nothing_about_the_choice(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    ids, _clients, chats = _people(app, db, seed, 2)
    bot = PollBot()
    poll = ask_in_chat(admin_client, db, bot, ids, anonymous=True)
    bot.presses(_button(db, ids[0], 1), chats[0])
    read_updates(db, bot)
    (edited,) = bot.sent("editMessageText")
    assert edited["chat_id"] == chats[0] and "reply_markup" not in edited
    assert "Середа" not in edited["text"] and "враховано" in edited["text"]
    assert len(bot.sent("answerCallbackQuery")) == 1
    # After the closing the buttons go from the other chat too; a late press is refused.
    late = _button(db, ids[1], 0)
    _expire(db, poll)
    tick(db, bot)
    tick(db, bot)
    assert [e["chat_id"] for e in bot.sent("editMessageText")] == chats
    bot.presses(late, chats[1])
    read_updates(db, bot)
    assert results(admin_client, poll)["voted"] == 1


def test_buttons_go_at_the_closing_also_after_a_vote_in_the_cabinet(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    ids, clients, chats = _people(app, db, seed, 1)
    bot = PollBot()
    poll = ask_in_chat(admin_client, db, bot, ids, anonymous=True)
    vote(clients[0], ids[0], poll, 0)
    _expire(db, poll)
    tick(db, bot)
    assert [e["chat_id"] for e in bot.sent("editMessageText")] == chats


def test_nobody_can_learn_who_chose_what(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    ids, clients, _chats = _people(app, db, seed, 4)
    poll = ask(admin_client, ids, anonymous=True)
    before = set(db.scalars(select(AuditLog.id)))
    for c, a, choice in zip(clients, ids, (0, 0, 1), strict=False):
        vote(c, a, poll, choice)

    # While it is open: only how many have voted.
    r = results(admin_client, poll)
    assert (r["voted"], r["hidden"], r["options"]) == (3, "open", [])
    assert r["answers"] == r["waiting"] == []
    names = [f"Таємний{i}" for i in range(4)]
    for url in (f"/polls/{poll}", f"/polls/{poll}/results.csv"):
        body = admin_client.get(url).text
        assert not any(name in body for name in names), url

    _expire(db, poll)
    assert totals(admin_client, poll) == [(2, 0, 2), (1, 0, 1), (0, 0, 0)]
    r = results(admin_client, poll)
    assert r["answers"] == r["waiting"] == []
    for url in (f"/polls/{poll}", f"/polls/{poll}/results.csv"):
        body = admin_client.get(url).text
        assert not any(name in body for name in names), url
    # The athlete's own cabinet knows only that the vote is used.
    (mine,) = clients[0].get(f"/api/v1/my/athletes/{ids[0]}/polls").json()
    assert mine["answered"] and mine["choices"] == []

    # The change log: no entry of a vote, in any words.
    db.expire_all()
    fresh = [x for x in db.scalars(select(AuditLog)) if x.id not in before]
    assert {x.entity_type for x in fresh} <= {"poll"} and {x.action for x in fresh} == {"export"}
    # The database: no answer rows; the counters and the marks have no time and no author.
    assert db.scalars(select(PollAnswer)).all() == []
    for model in (PollTally, PollRecipient):
        columns = {c.name for c in model.__table__.columns}
        assert not columns & {"created_at", "updated_at", "created_by", "updated_by"}
    dump = json.dumps(
        [list(map(str, row)) for row in db.execute(text("SELECT * FROM poll_tally")).all()]
    )
    assert not any(a in dump for a in ids)


def test_few_votes_are_not_shown_even_after_the_closing(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    ids, clients, _chats = _people(app, db, seed, 3)
    poll = ask(admin_client, ids, anonymous=True)
    vote(clients[0], ids[0], poll, 0)
    vote(clients[1], ids[1], poll, 0)
    _expire(db, poll)
    r = results(admin_client, poll)
    assert (r["voted"], r["hidden"], r["options"]) == (2, "few", [])
    page = admin_client.get(f"/polls/{poll}").text
    assert 'data-poll-hidden="few"' in page and "data-poll-table" not in page


def test_several_choices_are_answered_in_the_cabinet(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    ids, clients, chats = _people(app, db, seed, 3)
    bot, post = PollBot(), Post(db)
    poll = ask(admin_client, ids, anonymous=True, multiple=True)
    post.run()
    tick(db, bot)
    assert bot.calls == []  # only the text with the way to the cabinet
    assert sorted(m["chat_id"] for m in post.bot.sent()) == chats
    assert all("в особистому кабінеті" in m["text"] for m in post.bot.sent())
    for c, a in zip(clients, ids, strict=True):
        vote(c, a, poll, 0, 2)
    _expire(db, poll)
    r = results(admin_client, poll)
    assert (r["voted"], r["voted_cabinet"]) == (3, 3)
    assert totals(admin_client, poll) == [(3, 0, 3), (0, 0, 0), (3, 0, 3)]
    assert r["options"][0]["percent"] == 100 and utcnow()
