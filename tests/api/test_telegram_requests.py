"""Groups: ``/events`` (the club's coming competitions) and ``/ask`` (a member's request
that the people of the chat answer). Mocked Bot API, no real Telegram."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.athletes.models import Athlete
from app.modules.competitions.models import Registration, Tournament
from app.modules.telegram_hub.models import TgChat, TgConversation, TgRequest
from tests.api.conftest_b import athlete, set_level
from tests.api.test_telegram_hub import FakeTelegram, make_chat, poll, private, run, tg  # noqa: F401
from tests.conftest import Seed, club_day

GROUP = -100555


def group_msg(update_id: int, text: str) -> dict[str, Any]:
    msg = {
        "message_id": 9000 + update_id,
        "chat": {"id": GROUP, "type": "supergroup"},
        "from": {"id": 5, "first_name": "Ігор", "last_name": "Член"},
        "text": text,
    }
    return {"update_id": update_id, "message": msg}


def group(db: Session, seed: Seed, **kw: Any) -> TgChat:
    return make_chat(db, seed, chat_id=str(GROUP), kind="supergroup", title="Група клубу", **kw)


def last_text(tg: FakeTelegram) -> str:  # noqa: F811
    return str(tg.sent()[-1]["text"])


def tournaments(admin: TestClient, seed: Seed, db: Session) -> None:
    today = club_day()
    yes, no = athlete(admin, "Згоденко", None), athlete(admin, "Незгоденко", None)
    a_yes, a_no = db.get(Athlete, yes), db.get(Athlete, no)
    assert a_yes is not None and a_no is not None
    a_yes.consent_given, a_no.consent_given = True, False
    soon = Tournament(
        club_id=seed.club.id,
        name="Кубок міста",
        starts_on=today + timedelta(days=20),
        location="Львів",
    )
    far = Tournament(club_id=seed.club.id, name="Далекий", starts_on=today + timedelta(days=150))
    past = Tournament(club_id=seed.club.id, name="Минулий", starts_on=today - timedelta(days=5))
    db.add_all([soon, far, past])
    db.flush()
    for a in (a_yes, a_no):
        db.add(Registration(club_id=seed.club.id, athlete_id=a.id, tournament_id=soon.id))
    db.commit()


def test_events_answers_only_when_switched_on_and_respects_consent(
    admin_client: TestClient,
    seed: Seed,
    db: Session,
    tg: FakeTelegram,  # noqa: F811
) -> None:
    chat = group(db, seed)
    tournaments(admin_client, seed, db)
    tg.updates = [group_msg(1, "/events")]
    poll(db, tg)
    assert tg.sent() == []  # off by default: the bot stays silent

    r = admin_client.patch(f"/api/v1/telegram/chats/{chat.id}", json={"schedule_mode": "events"})
    assert r.status_code == 200 and r.json()["schedule_mode"] == "events", r.text
    tg.updates = [group_msg(2, "/events@club_bot")]
    poll(db, tg)
    text = last_text(tg)
    assert "Кубок міста" in text and "Львів" in text
    assert "Далекий" not in text and "Минулий" not in text
    assert "Згоденко" not in text  # "events": no names at all

    admin_client.patch(f"/api/v1/telegram/chats/{chat.id}", json={"schedule_mode": "people"})
    tg.updates = [group_msg(3, "/events 6")]
    poll(db, tg)
    text = last_text(tg)
    assert "Далекий" in text  # six months
    assert "Згоденко" in text and "Незгоденко" not in text
    assert "та ще 1" in text

    r = admin_client.patch(f"/api/v1/telegram/chats/{chat.id}", json={"schedule_mode": "x"})
    assert r.status_code == 422


def test_events_in_a_private_chat_needs_a_link_and_never_names(
    admin_client: TestClient,
    seed: Seed,
    db: Session,
    tg: FakeTelegram,  # noqa: F811
) -> None:
    tournaments(admin_client, seed, db)
    tg.updates = [private(1, 70, "/events")]
    poll(db, tg)
    assert "Кубок міста" not in last_text(tg) and "/start" in last_text(tg)
    conv = db.scalars(select(TgConversation).where(TgConversation.chat_id == "70")).one()
    conv.entity_type, conv.entity_id = "athlete", athlete(admin_client, "Свій", None)
    db.commit()
    tg.updates = [private(2, 70, "/events")]
    poll(db, tg)
    assert "Кубок міста" in last_text(tg) and "Згоденко" not in last_text(tg)


def test_ask_is_stored_answered_as_a_reply_and_closed(
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
    db: Session,
    tg: FakeTelegram,  # noqa: F811
) -> None:
    chat = group(db, seed)
    tg.updates = [group_msg(1, "/ask Коли виїзд?")]
    poll(db, tg)
    assert db.scalars(select(TgRequest)).all() == [] and tg.sent() == []  # off by default

    r = admin_client.patch(f"/api/v1/telegram/chats/{chat.id}", json={"allow_requests": True})
    assert r.json()["allow_requests"] is True
    tg.updates = [group_msg(2, "/ask"), group_msg(3, "/ask Коли виїзд?"), group_msg(4, "/ask Ще")]
    poll(db, tg)
    texts = [str(b["text"]) for b in tg.sent()]
    assert "наприклад" in texts[0] and "передано" in texts[1]
    reqs = admin_client.get(f"/api/v1/telegram/chats/{chat.id}/requests").json()
    assert sorted(x["text"] for x in reqs) == ["Коли виїзд?", "Ще"]
    assert {x["status"] for x in reqs} == {"open"}
    first = next(x for x in reqs if x["text"] == "Коли виїзд?")
    other = next(x for x in reqs if x["text"] == "Ще")

    page = admin_client.get(f"/telegram/chats/{chat.id}")
    assert "Коли виїзд?" in page.text and "data-answer" in page.text
    assert "data-open-requests" in admin_client.get("/telegram/chats").text
    compose = admin_client.get(f"/telegram/posts/new?chat={chat.id}&request_id={first['id']}")
    assert "data-answering" in compose.text and "Коли виїзд?" in compose.text

    # A coach without the right to post in this chat sees neither the chat nor its requests.
    set_level(admin_client, seed, "telegram", "write")
    assert coach_client.get(f"/api/v1/telegram/chats/{chat.id}/requests").status_code == 404
    assert coach_client.post(f"/api/v1/telegram/requests/{first['id']}/close").status_code == 404
    r = coach_client.post(
        "/api/v1/telegram/posts", json={"chat_id": chat.id, "text": "x", "request_id": first["id"]}
    )
    assert r.status_code == 404
    admin_client.patch(
        f"/api/v1/telegram/chats/{chat.id}",
        json={"post_user_ids": [seed.coach.id], "allow_requests": True},
    )
    r = coach_client.post(
        "/api/v1/telegram/posts",
        json={"chat_id": chat.id, "text": "У суботу о 7:00", "request_id": first["id"]},
    )
    assert r.status_code == 201, r.text
    before = len(tg.sent())
    assert run(db)["posts"] == 1
    sent = tg.sent()[before]
    assert sent["reply_parameters"]["message_id"] == 9003
    assert sent["reply_parameters"]["allow_sending_without_reply"] is True

    assert coach_client.post(f"/api/v1/telegram/requests/{other['id']}/close").status_code == 200
    reqs = admin_client.get(f"/api/v1/telegram/chats/{chat.id}/requests").json()
    assert {x["text"]: x["status"] for x in reqs} == {"Коли виїзд?": "answered", "Ще": "closed"}
    assert next(x for x in reqs if x["status"] == "answered")["post_id"] == r.json()["id"]
    assert "data-open-requests" not in admin_client.get("/telegram/chats").text


def test_a_request_of_another_chat_cannot_be_answered_here(
    admin_client: TestClient,
    seed: Seed,
    db: Session,
    tg: FakeTelegram,  # noqa: F811
) -> None:
    chat = group(db, seed, allow_requests=True)
    other = make_chat(db, seed)
    tg.updates = [group_msg(1, "/ask Питання")]
    poll(db, tg)
    req = db.scalars(select(TgRequest)).one()
    r = admin_client.post(
        "/api/v1/telegram/posts", json={"chat_id": other.id, "text": "x", "request_id": req.id}
    )
    assert r.status_code == 404
    db.expire_all()
    assert db.scalars(select(TgRequest)).one().status == "open"
    assert chat.id == req.chat_ref_id
