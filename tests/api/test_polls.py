"""Polls: one answer per athlete across Telegram and the cabinet, the deadline, the
results and their CSV with the rights of the broadcasts, and what a poll may be."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.i18n import get_translator
from app.core.models import AuditLog
from app.modules.broadcast import engine
from app.modules.broadcast.models import Broadcast
from app.modules.notifications.models import Delivery
from app.modules.polls.domain import clean
from app.modules.polls.models import Poll, PollAnswer, PollMessage
from tests.api.broadcast_helpers import (
    API,
    Post,
    account,
    at,
    confirm,
    draft,
    person,
    preview,
    send,
)
from tests.api.conftest_b import club, disable_module, set_level
from tests.api.polls_helpers import (
    OPTIONS,
    PollBot,
    ask,
    ask_in_chat,
    question,
    read_updates,
    results,
    tick,
    totals,
    vote,
)
from tests.conftest import Seed, page_csrf, web_login

PASSWORD = "Long-Enough-Pass-2026"


def _signed_in(app: FastAPI, username: str) -> TestClient:
    c = TestClient(app)
    web_login(c, username, PASSWORD)
    return c


def _one(
    app: FastAPI, db: Session, seed: Seed, name: str = "Опитаний", chat: str = "7001"
) -> tuple[str, TestClient]:
    """An adult athlete with a cabinet and a chat with the bot."""
    athlete_id = person(db, seed, name)
    username = f"u{chat}"
    account(db, seed, username, athlete_id, chat=chat)
    return athlete_id, _signed_in(app, username)


# ---- one answer per athlete -----------------------------------------------------------------


def test_answers_in_telegram_and_the_cabinet_count_once(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a, c = _one(app, db, seed)
    bot = PollBot()
    poll = ask_in_chat(admin_client, db, bot, [a])
    (sent,) = bot.sent("sendPoll")
    assert sent["chat_id"] == "7001" and sent["is_anonymous"] is False
    assert [o["text"] for o in sent["options"]] == OPTIONS
    assert sent["question"] == "Коли зручно тренуватися?"  # one's own chat: no name

    bot.answers(bot.poll_id(), 7001, 0)
    read_updates(db, bot)
    assert totals(admin_client, poll) == [(0, 1, 1), (0, 0, 0), (0, 0, 0)]
    (mine,) = c.get(f"/api/v1/my/athletes/{a}/polls").json()
    assert mine["answered"] and mine["choices"] == [0]
    assert mine["closes_at"].endswith("Z") and results(admin_client, poll)["not_in_telegram"] == 0

    # The same athlete answers in the cabinet: the last answer replaces the first.
    vote(c, a, poll, 2)
    r = results(admin_client, poll)
    assert (r["invited"], r["voted"]) == (1, 1) and r["waiting"] == []
    assert totals(admin_client, poll) == [(0, 0, 0), (0, 0, 0), (1, 0, 1)]
    assert [(x["choices"], x["channel"]) for x in r["answers"]] == [([OPTIONS[2]], "cabinet")]

    # And back in Telegram.
    bot.answers(bot.poll_id(), 7001, 1)
    read_updates(db, bot)
    assert totals(admin_client, poll) == [(0, 0, 0), (0, 1, 1), (0, 0, 0)]
    assert len(db.scalars(select(PollAnswer)).all()) == 1


def test_vote_taken_back_in_telegram(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a, c = _one(app, db, seed)
    bot = PollBot()
    poll = ask_in_chat(admin_client, db, bot, [a])
    bot.answers(bot.poll_id(), 7001, 0)
    bot.answers(bot.poll_id(), 7001)
    read_updates(db, bot)
    r = results(admin_client, poll)
    assert r["voted"] == 0 and [w["athlete_id"] for w in r["waiting"]] == [a]
    # An answer given later in the cabinet is not undone by it.
    vote(c, a, poll, 1)
    bot.answers(bot.poll_id(), 7001)
    read_updates(db, bot)
    assert totals(admin_client, poll)[1] == (1, 0, 1)


def test_two_parents_of_two_children(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    first = person(db, seed, "Перша", years=9)
    second = person(db, seed, "Друга", years=11)
    account(db, seed, "mother", first, second, relation="parent", chat="7101")
    account(db, seed, "father", first, relation="parent", chat="7102")
    bot = PollBot()
    poll = ask_in_chat(admin_client, db, bot, [first, second])
    # A poll per child and chat, each with the child's name.
    asked = sorted((p["chat_id"], p["question"].split(":")[0]) for p in bot.sent("sendPoll"))
    assert [chat for chat, _ in asked] == ["7101", "7101", "7102"]
    assert {name.split()[0] for chat, name in asked if chat == "7101"} == {"Перша", "Друга"}

    rows = {(m.chat_id, m.athlete_id): m.tg_poll_id for m in db.scalars(select(PollMessage))}
    bot.answers(str(rows["7101", first]), 7101, 0)
    bot.answers(str(rows["7101", second]), 7101, 1)
    bot.answers(str(rows["7102", first]), 7102, 2)  # the other parent changes the first's
    read_updates(db, bot)
    r = results(admin_client, poll)
    assert (r["invited"], r["voted"]) == (2, 2)
    assert totals(admin_client, poll) == [(0, 0, 0), (0, 1, 1), (0, 1, 1)]
    mother = _signed_in(app, "mother")
    assert mother.get(f"/api/v1/my/athletes/{first}/polls").json()[0]["choices"] == [2]


def test_forwarded_poll_and_strangers_do_not_count(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a, _c = _one(app, db, seed)
    bot = PollBot()
    poll = ask_in_chat(admin_client, db, bot, [a])
    bot.answers(bot.poll_id(), 9999, 0)  # answered a forwarded copy
    bot.answers("tg-unknown", 7001, 0)
    bot.answers(bot.poll_id(), 7001, 7)  # no such option
    read_updates(db, bot)
    assert results(admin_client, poll)["voted"] == 0


def test_cabinet_answers_only_for_ones_own_and_only_a_poll_sent_to_them(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a, c = _one(app, db, seed)
    b, other = _one(app, db, seed, "Інший", "7002")
    poll = ask(admin_client, [a])
    vote(other, a, poll, 0, expect=404)  # somebody else's athlete
    vote(other, b, poll, 0, expect=404)  # the own one, whom nobody asked
    assert other.get(f"/api/v1/my/athletes/{b}/polls").json() == []
    assert poll not in other.get("/my/polls").text
    for wrong in ([], [0, 1], [3], [-1]):
        assert vote(c, a, poll, *wrong, expect=422)["errors"]["choices"]
    assert results(admin_client, poll)["voted"] == 0


# ---- the deadline ------------------------------------------------------------------------------


def _expire(db: Session, poll_id: str) -> None:
    db.execute(
        update(Poll).where(Poll.id == poll_id).values(closes_at=utcnow() - timedelta(minutes=1))
    )
    db.commit()


def test_closed_after_the_deadline(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a, c = _one(app, db, seed)
    bot = PollBot()
    poll = ask_in_chat(admin_client, db, bot, [a])
    vote(c, a, poll, 1)
    _expire(db, poll)
    # Closed by the moment itself, before the job has run, in both channels.
    r = vote(c, a, poll, 2, expect=422)
    assert r["errors"] == {"choices": "polls.error.closed"}
    page = c.get("/my/polls").text
    assert poll in page and f'action="/my/polls/{poll}' not in page
    assert results(admin_client, poll)["poll"]["is_open"] is False

    tick(db, bot)
    row = db.get(Poll, poll)
    assert row is not None and row.status == "closed" and row.closed_at is not None
    # Telegram was told the deadline with the poll, so it needs no second call.
    assert "close_date" in bot.sent("sendPoll")[0] and bot.sent("stopPoll") == []
    vote(c, a, poll, 2, expect=422)


def test_answer_given_in_time_and_read_late_counts(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """Telegram closes its poll at the deadline itself: what it reports was in time."""
    a, _c = _one(app, db, seed)
    bot = PollBot()
    poll = ask_in_chat(admin_client, db, bot, [a])
    _expire(db, poll)
    tick(db, bot)
    bot.answers(bot.poll_id(), 7001, 0)
    read_updates(db, bot)
    assert totals(admin_client, poll)[0] == (0, 1, 1)
    # Not for ever, and not when Telegram was not told the deadline.
    bot.answers(bot.poll_id(), 7001, 1)
    read_updates(db, bot, utcnow() + timedelta(days=2))
    db.execute(update(PollMessage).values(self_closing=False))
    db.commit()
    bot.answers(bot.poll_id(), 7001, 2)
    read_updates(db, bot)
    assert totals(admin_client, poll)[0] == (0, 1, 1)


def test_nothing_counts_after_closing_by_hand(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a, _c = _one(app, db, seed)
    bot = PollBot()
    poll = ask_in_chat(admin_client, db, bot, [a])
    assert admin_client.post(f"/api/v1/polls/{poll}/close").status_code == 200
    bot.answers(bot.poll_id(), 7001, 0)
    read_updates(db, bot)
    read_updates(db, bot, utcnow() + timedelta(days=2, hours=1))
    assert results(admin_client, poll)["voted"] == 0


def test_closing_by_hand_and_a_far_deadline_stop_the_poll_in_telegram(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a, c = _one(app, db, seed)
    bot = PollBot()
    poll = ask_in_chat(admin_client, db, bot, [a], closes_at=at(utcnow() + timedelta(days=60)))
    assert "close_date" not in bot.sent("sendPoll")[0]  # more than Telegram accepts
    assert admin_client.post(f"/api/v1/polls/{poll}/close").status_code == 200
    vote(c, a, poll, 0, expect=422)
    bot.refuse["stopPoll"] = (502, "Bad Gateway")
    tick(db, bot)
    del bot.refuse["stopPoll"]
    for _ in range(3):
        tick(db, bot)
    assert len(bot.sent("stopPoll")) == 2  # tried again after the failure, then done
    assert len(bot.sent("sendPoll")) == 1


def test_deadline_is_club_wall_clock(admin_client: TestClient, db: Session, seed: Seed) -> None:
    a = person(db, seed, "Час")
    account(db, seed, "clock", a)
    day = (utcnow() + timedelta(days=5)).date()
    poll = ask(admin_client, [a], closes_at=f"{day}T18:30")
    r = admin_client.get(f"/polls/{poll}").text
    assert f"{day:%d.%m.%Y} 18:30" in r


def test_the_hour_the_clocks_repeat_in_autumn() -> None:
    zone, t = ZoneInfo("Europe/Kyiv"), get_translator("uk")
    raw = question(closes_at="2027-10-31T03:30")  # 00:30 and 01:30 UTC
    for opens, closes in (("00:00", "00:30"), ("00:45", "01:30")):
        moment = datetime.fromisoformat(f"2027-10-31T{opens}+00:00")
        spec = clean(raw, t, zone=zone, opens=moment)
        assert f"{spec.closes_at:%H:%M}" == closes


def test_deadline_within_the_quiet_hours_is_refused(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """Planned for the evening, answers until the morning: Telegram and the mail are held
    until then, so nobody could answer there."""
    a = person(db, seed, "Тихий")
    account(db, seed, "quiet", a, chat="7009")
    day = (utcnow() + timedelta(days=5)).date()
    poll = {"message_type": "poll", "scheduled_at": f"{day}T22:00"}
    poll["payload"] = question(closes_at=f"{day + timedelta(days=1)}T07:00")
    b = draft(admin_client, [a], **poll)
    r = admin_client.get(f"{API}/{b}/preview")
    assert r.status_code == 422 and r.json()["errors"] == {"closes_at": "polls.error.closes_quiet"}
    # The cabinet alone has no quiet hours.
    preview(admin_client, draft(admin_client, [a], channels=["in_app"], **poll))


def test_text_with_the_question_fits_telegram(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Довгий")
    account(db, seed, "long", a)
    poll = {"message_type": "poll", "payload": question(question="П" * 250), "text": "Т" * 3500}
    r = admin_client.get(f"{API}/{draft(admin_client, [a], **poll)}/preview")
    assert r.status_code == 422 and r.json()["errors"] == {"text": "polls.error.text_long"}
    preview(admin_client, draft(admin_client, [a], channels=["email"], **poll))


# ---- sending -------------------------------------------------------------------------------------


def test_sent_once_after_the_text_and_retried_after_a_failure(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a, _c = _one(app, db, seed)
    bot = PollBot()
    ask(admin_client, [a])
    tick(db, bot)
    assert bot.calls == []  # the text of the broadcast has not gone yet
    post = Post(db)
    post.run()
    (text,) = post.bot.sent()
    assert "Коли зручно" in text["text"].replace("\\", "")
    bot.refuse["sendPoll"] = (500, "Internal")
    tick(db, bot)
    del bot.refuse["sendPoll"]
    for _ in range(3):
        tick(db, bot)
    assert len(bot.sent("sendPoll")) == 2  # the refused one and the one that went


def test_blocked_bot_is_not_tried_again(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a, c = _one(app, db, seed)
    bot = PollBot()
    bot.refuse["sendPoll"] = (403, "Forbidden: bot was blocked by the user")
    poll = ask_in_chat(admin_client, db, bot, [a])
    tick(db, bot)
    assert len(bot.sent("sendPoll")) == 1
    assert results(admin_client, poll)["not_in_telegram"] == 1
    assert "data-poll-not-in-telegram" in admin_client.get(f"/polls/{poll}").text
    vote(c, a, poll, 0)  # the cabinet still takes the answer


def test_nothing_is_sent_or_counted_with_the_module_off(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a, c = _one(app, db, seed)
    bot = PollBot()
    poll = ask_in_chat(admin_client, db, bot, [a])
    second = ask(admin_client, [a])
    Post(db).run()
    disable_module(admin_client, "polls")
    tick(db, bot)
    assert len(bot.sent("sendPoll")) == 1
    bot.answers(bot.poll_id(), 7001, 0)
    read_updates(db, bot)
    assert db.scalars(select(PollAnswer)).all() == []
    assert c.get("/my/polls").status_code in (403, 404)
    assert 'href="/my/polls"' not in c.get("/my").text
    assert admin_client.get(f"/polls/{poll}").status_code in (403, 404)
    assert second
    r = admin_client.post(
        API,
        json={
            "title": "Т",
            "text": "Т",
            "selection": {"athletes": [a]},
            "message_type": "poll",
            "payload": question(),
        },
    )
    assert r.status_code == 422


# ---- participation -----------------------------------------------------------------------------


def test_participation_is_named_and_shows_who_has_not_answered(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a, c = _one(app, db, seed)
    b = person(db, seed, "Мовчазний")
    account(db, seed, "silent", b)
    event: dict[str, Any] = {
        "kind": "tournament",
        "subject": "Кубок міста",
        "subject_on": "2027-02-14",
        "question": "",
        "options": [],
    }
    poll = ask(admin_client, [a, b], **event)
    r = results(admin_client, poll)
    assert r["poll"]["question"] == "Турнір «Кубок міста, 14.02.2027»: чи берете ви участь?"
    assert r["poll"]["options"] == ["Беру участь", "Не беру участі", "Ще не визначився"]
    vote(c, a, poll, 0)
    r = results(admin_client, poll)
    assert [(x["athlete_id"], x["choices"]) for x in r["answers"]] == [(a, ["Беру участь"])]
    assert [x["athlete_id"] for x in r["waiting"]] == [b]
    page = admin_client.get(f"/polls/{poll}").text
    waiting = page[page.index("data-poll-waiting") :]
    assert "Мовчазний" in waiting and "Опитаний" not in waiting

    bad = question(**event, anonymous=True)
    r2 = admin_client.post(
        API,
        json={
            "title": "Т",
            "text": "Т",
            "selection": {"athletes": [a]},
            "message_type": "poll",
            "payload": bad,
        },
    )
    assert r2.json()["errors"] == {"anonymous": "polls.error.participation_named"}


@pytest.mark.parametrize(
    ("over", "field"),
    [
        ({"question": " "}, "question"),
        ({"question": "х" * 251}, "question"),
        ({"options": ["Один"]}, "options"),
        ({"options": [str(n) for n in range(11)]}, "options"),
        ({"options": ["Так", "так "]}, "options"),
        ({"options": ["Так", "х" * 101]}, "options"),
        ({"closes_at": ""}, "closes_at"),
        ({"closes_at": "завтра"}, "closes_at"),
        ({"closes_at": "2020-01-01T10:00"}, "closes_at"),
        ({"closes_at": "2099-01-01T10:00"}, "closes_at"),
        ({"kind": "other"}, "kind"),
        ({"kind": "training", "subject": ""}, "subject"),
        ({"kind": "training", "subject": "Зал", "subject_on": "31.31"}, "subject_on"),
        ({"options": 5}, "options"),
        ({"options": [["а"], ["б"]]}, "options"),
        ({"options": ["а", "а\u200b"]}, "options"),
        ({"question": {"a": 1}}, "question"),
        ({"closes_at": "0001-01-01T00:00"}, "closes_at"),
    ],
)
def test_what_a_poll_may_not_be(
    admin_client: TestClient, db: Session, seed: Seed, over: dict[str, Any], field: str
) -> None:
    a = person(db, seed, "Правила")
    r = admin_client.post(
        API,
        json={
            "title": "Т",
            "text": "Т",
            "selection": {"athletes": [a]},
            "message_type": "poll",
            "payload": question(**over),
        },
    )
    assert r.status_code == 422 and [*r.json()["errors"]] == [field]


def test_ten_options_are_enough_and_two_the_least(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Межі")
    account(db, seed, "limits", a)
    for n in (2, 10):
        poll = ask(admin_client, [a], options=[f"Варіант {i}" for i in range(n)])
        assert len(results(admin_client, poll)["options"]) == n


def test_draft_whose_deadline_has_passed_is_not_sent(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Запізнілий")
    account(db, seed, "late", a)
    b = draft(admin_client, [a], message_type="poll", payload=question())
    seen = preview(admin_client, b)
    row = db.get(Broadcast, b)
    assert row is not None
    row.payload = {**row.payload, "closes_at": (utcnow() - timedelta(hours=1)).isoformat()}
    db.commit()
    for r in (
        admin_client.get(f"{API}/{b}/preview"),
        admin_client.post(f"{API}/{b}/confirm", json={"fingerprint": seen["fingerprint"]}),
    ):
        assert r.status_code == 422
        assert r.json()["errors"] == {"closes_at": "polls.error.closes_passed"}
    db.expire_all()
    assert db.scalars(select(Poll)).all() == []
    assert admin_client.get(f"{API}/{b}").json()["status"] == "draft"


# ---- rights ------------------------------------------------------------------------


def _csv(client: TestClient, poll: str, prefix: str = "/api/v1") -> Any:
    return client.get(f"{prefix}/polls/{poll}/results.csv")


def test_csv_and_results_follow_the_rights_of_the_broadcast(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    a, c = _one(app, db, seed)
    poll = ask(admin_client, [a])
    broadcast = results(admin_client, poll)["poll"]["broadcast_id"]
    vote(c, a, poll, 0)
    reads = (
        f"/api/v1/polls?broadcast_id={broadcast}",
        f"/api/v1/polls/{poll}/results",
        f"/api/v1/polls/{poll}/results.csv",
        f"/polls/{poll}/results.csv",
        f"/polls/{poll}",
    )
    # A coach without the right; then with it, but the broadcast is somebody else's: the
    # poll answers exactly as the broadcast does.
    for level, expected in (("none", 403), ("read", 404), ("write", 404)):
        set_level(admin_client, seed, "broadcast", level)
        assert coach_client.get(f"{API}/{broadcast}").status_code == expected
        assert {coach_client.get(u).status_code for u in reads} == {expected}
    assert coach_client.post(f"/api/v1/polls/{poll}/close").status_code == 404
    # An athlete has no way to the results, their own poll or not.
    assert {c.get(u).status_code for u in reads} <= {403, 404}
    assert c.post(f"/api/v1/polls/{poll}/close").status_code in (403, 404)
    assert {admin_client.get(u).status_code for u in reads} == {200}


def test_results_of_a_poll_among_debtors_need_the_right_to_payments(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Учень", member_club=club(admin_client, "Зал", [seed.coach.id]))
    account(db, seed, "pupil", a)
    c = _signed_in(app, "pupil")
    set_level(admin_client, seed, "broadcast", "write")
    set_level(admin_client, seed, "athlete.core", "read")
    poll = ask(coach_client, [a])
    vote(c, a, poll, 0)
    b = db.get(Broadcast, results(admin_client, poll)["poll"]["broadcast_id"])
    assert b is not None
    b.selection = {"segments": ["debtors"]}
    db.commit()
    set_level(admin_client, seed, "membership.payment", "none")
    r = results(coach_client, poll)
    assert (r["hidden"], r["invited"], r["voted"]) == ("people", 0, 0)
    assert (r["options"], r["answers"], r["waiting"], r["unseen"]) == ([], [], [], 0)
    page = coach_client.get(f"/polls/{poll}").text
    assert 'data-poll-hidden="people"' in page
    assert "data-poll-voted" not in page and "data-poll-waiting" not in page
    text = coach_client.get(f"/polls/{poll}/results.csv").content.decode("utf-8-sig")
    assert "Запитали" not in text and "Беру" not in text and "Кабінет" not in text
    assert results(admin_client, poll)["voted"] == 1


def test_coach_reads_the_own_poll_and_needs_write_to_close(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    hall = club(admin_client, "Зал тренера", [seed.coach.id])
    a = person(db, seed, "Учень", member_club=hall)
    account(db, seed, "pupil", a)
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "broadcast", "write")
    poll = ask(coach_client, [a])
    vote(_signed_in(app, "pupil"), a, poll, 0)
    assert [x["athlete_id"] for x in results(coach_client, poll)["answers"]] == [a]
    assert _csv(coach_client, poll).status_code == 200
    assert "data-poll-csv" in coach_client.get(f"/polls/{poll}").text
    set_level(admin_client, seed, "broadcast", "read")
    # Reads the results, takes no file of them.
    assert {_csv(coach_client, poll, p).status_code for p in ("", "/api/v1")} == {403}
    assert "data-poll-csv" not in coach_client.get(f"/polls/{poll}").text
    assert coach_client.post(f"/api/v1/polls/{poll}/close").status_code == 403
    assert f'action="/polls/{poll}/close"' not in coach_client.get(f"/polls/{poll}").text
    # The athlete moves to a club the coach does not work with: counted, not named.
    other = club(admin_client, "Інший зал")
    r = admin_client.patch(f"/api/v1/athletes/{a}", json={"member_club": other})
    assert r.status_code == 200, r.text
    r2 = results(coach_client, poll)
    assert (r2["voted"], r2["answers"], r2["unseen"]) == (1, [], 1)
    set_level(admin_client, seed, "broadcast", "write")
    assert "Учень" not in _csv(coach_client, poll).text
    assert "Учень" not in coach_client.get(f"/polls/{poll}").text


def test_csv_holds_the_table_and_the_answers_and_is_logged(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a, c = _one(app, db, seed, "=Формула")
    b = person(db, seed, "Мовчазний")
    account(db, seed, "silent", b)
    poll = ask(admin_client, [a, b], options=["=1+1", "Ні"])
    vote(c, a, poll, 0)
    r = _csv(admin_client, poll, "")
    assert r.content.startswith(b"\xef\xbb\xbf") and "text/csv" in r.headers["content-type"]
    lines = [line.split(";") for line in r.content.decode("utf-8-sig").splitlines()]
    assert ["'=1+1", "1", "0", "1", "100"] in lines and ["Ні", "0", "0", "0", "0"] in lines
    assert ["Відповіли", "1", "0", "1", ""] in lines
    assert any(x[0].startswith("'=Формула") and x[1:3] == ["'=1+1", "Кабінет"] for x in lines)
    assert any("Мовчазний" in x[0] and x[1] == "Ще не відповіли" for x in lines if len(x) > 1)
    log = db.scalars(select(AuditLog).where(AuditLog.action == "export")).all()
    assert [(x.entity_type, x.entity_id) for x in log] == [("poll", poll)]


def test_another_clubs_poll_is_not_found(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    from app.core.models import Club

    a, c = _one(app, db, seed)
    poll = ask(admin_client, [a])
    other = Club(name="Other", slug="other")
    db.add(other)
    db.flush()
    db.execute(update(Poll).where(Poll.id == poll).values(club_id=other.id))
    db.commit()
    assert admin_client.get(f"/api/v1/polls/{poll}/results").status_code == 404
    assert c.get(f"/api/v1/my/athletes/{a}/polls").json() == []
    vote(c, a, poll, 0, expect=404)


# ---- the pages -----------------------------------------------------------------------------------


def test_cabinet_page_card_and_menu(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a, c = _one(app, db, seed)
    assert "/my/polls?a=" not in c.get("/my").text
    poll = ask(admin_client, [a], multiple=True)
    home = c.get("/my").text
    assert "/my/polls?a=" in home and "Коли зручно" in home
    token = page_csrf(c, "/my/polls")
    empty = c.post(f"/my/polls/{poll}?a={a}", data={"csrf_token": token})
    assert empty.status_code == 422 and "Оберіть відповідь." in empty.text
    r = c.post(
        f"/my/polls/{poll}?a={a}",
        data={"csrf_token": token, "choices": ["0", "2"]},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == f"/my/polls?a={a}"
    assert totals(admin_client, poll) == [(1, 0, 1), (0, 0, 0), (1, 0, 1)]
    assert "/my/polls?a=" not in c.get("/my").text
    assert (
        c.post(
            f"/my/polls/{poll}?a={a}", data={"choices": "0"}, headers={"X-CSRF-Token": ""}
        ).status_code
        == 403
    )


def test_window_of_the_broadcast_offers_the_poll(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Вікно")
    account(db, seed, "window", a)
    token = page_csrf(admin_client, "/broadcasts/new")
    form: dict[str, Any] = {
        "csrf_token": token,
        "title": "Опитування",
        "text": "Дайте відповідь.",
        "message_type": "poll",
        "athletes": a,
        "audience": "family",
        "channel_1": "in_app",
        "when": "now",
        "kind": "custom",
        "question": "Коли?",
        "options": "Зранку\r\n\r\nУвечері",
        "closes_at": "",
    }
    r = admin_client.post("/broadcasts", data=form)
    assert r.status_code == 422 and "data-poll-form" in r.text
    assert "Зранку" in r.text and "Вкажіть, до якого часу" in r.text
    form["closes_at"] = at(utcnow() + timedelta(days=1))
    r = admin_client.post("/broadcasts", data=form, follow_redirects=False)
    assert r.status_code == 303, r.text
    edit = r.headers["location"].replace("/review", "/edit")
    page = admin_client.get(edit).text
    assert "Зранку\nУвечері" in page and form["closes_at"] in page
    # A time typed and then given up ("now") does not count.
    form["scheduled_at"] = at(utcnow() + timedelta(days=3))
    r = admin_client.post("/broadcasts", data=form)
    assert r.status_code == 200 and "data-confirm-broadcast" in r.text
    # Planned for a time after the deadline: the last step refuses.
    r = admin_client.post("/broadcasts", data=form | {"when": "later"})
    assert "data-confirm-broadcast" not in r.text and "щонайменше 10 хвилин" in r.text


def test_schedule_after_the_deadline_is_refused_in_the_api_too(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Плановий")
    account(db, seed, "planned", a)
    planned = at(utcnow() + timedelta(days=30))
    b = draft(admin_client, [a], message_type="poll", payload=question(), scheduled_at=planned)
    r = admin_client.get(f"{API}/{b}/preview")
    assert r.status_code == 422 and r.json()["errors"] == {"closes_at": "polls.error.closes_soon"}


def test_planned_poll_whose_deadline_has_passed_is_cancelled(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The server was off at the planned time and is back after the deadline."""
    a = person(db, seed, "Прострочений")
    account(db, seed, "overdue", a)
    planned = utcnow() + timedelta(days=1)
    b = draft(
        admin_client,
        [a],
        message_type="poll",
        payload=question(closes_at=at(planned + timedelta(hours=14))),
        scheduled_at=at(planned),
    )
    confirm(admin_client, b)
    db.expire_all()
    row = db.get_one(Broadcast, b)
    row.scheduled_at = utcnow() - timedelta(hours=2)
    row.payload = {**row.payload, "closes_at": (utcnow() - timedelta(hours=1)).isoformat()}
    db.commit()
    engine.run(db)
    db.expire_all()
    row = db.get_one(Broadcast, b)
    assert (row.status, row.reason) == ("cancelled", "too_late")
    assert db.scalars(select(Poll)).all() == []


def test_broadcast_is_not_repeated_after_its_poll_has_closed(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    reached, unreached = person(db, seed, "Досяжний"), person(db, seed, "Без каналу")
    account(db, seed, "reached", reached)
    poll = ask(admin_client, [reached, unreached])
    account(db, seed, "later", unreached)
    b = results(admin_client, poll)["poll"]["broadcast_id"]
    assert admin_client.post(f"/api/v1/polls/{poll}/close").status_code == 200
    r = admin_client.post(f"{API}/{b}/retry", json={})
    assert r.status_code == 422 and r.json()["errors"] == {"closes_at": "polls.error.closed"}


def test_nobody_is_invited_to_a_poll_closed_while_the_text_waited(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a, _c = _one(app, db, seed)
    b = send(
        admin_client, [a], message_type="poll", payload=question(), channels=["telegram", "in_app"]
    )
    poll = admin_client.get("/api/v1/polls", params={"broadcast_id": b}).json()["id"]
    assert admin_client.post(f"/api/v1/polls/{poll}/close").status_code == 200
    post = Post(db)
    for _ in range(3):
        post.run()
    # Neither the first channel nor the one after it.
    assert post.chats() == []
    assert db.scalars(select(Delivery).where(Delivery.status == "sent")).all() == []
    shown = admin_client.get(f"{API}/{b}").json()
    assert shown["status"] == "done" and shown["counts"] == {"cancelled": 1}
    assert shown["payload"]["options"] == question()["options"]


def test_nobody_is_invited_after_the_module_was_switched_off(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a, _c = _one(app, db, seed)
    ask(admin_client, [a], channels=["telegram", "in_app"])
    disable_module(admin_client, "polls")
    post = Post(db)
    for _ in range(3):
        post.run()
    assert post.chats() == []
    assert db.scalars(select(Delivery).where(Delivery.status == "sent")).all() == []


def test_the_help_about_polls_opens_a_page(admin_client: TestClient) -> None:
    assert 'href="/polls"' in admin_client.get("/help/polls").text
    r = admin_client.get("/polls")
    assert r.status_code == 200 and r.url.path == "/broadcasts"


def test_the_page_of_the_broadcast_links_the_results(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a, _ = _one(app, db, seed)
    poll = ask(admin_client, [a])
    b = db.scalars(select(Poll.broadcast_id).where(Poll.id == poll)).one()
    assert f'href="/polls/{poll}"' in admin_client.get(f"/broadcasts/{b}").text


def test_change_log_of_a_named_answer(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a, c = _one(app, db, seed)
    poll = ask(admin_client, [a])
    vote(c, a, poll, 0)
    vote(c, a, poll, 1)
    rows = db.scalars(select(AuditLog).where(AuditLog.entity_type == "poll_answer")).all()
    assert sorted(r.action for r in rows) == ["create", "update"]
    changed = next(r for r in rows if r.action == "update")
    assert changed.changes["choices"] == [[0], [1]]
    # The question may be about money or health, as the text of a broadcast: not in the log.
    made = db.scalars(select(AuditLog).where(AuditLog.entity_type == "poll")).all()
    assert made and "Коли зручно" not in str([(r.changes, r.summary) for r in made])
    page = admin_client.get("/admin/audit")
    assert page.status_code == 200 and "варіант 2" in page.text
