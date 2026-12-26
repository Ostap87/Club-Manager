"""Telegram hub against a mocked Bot API (``httpx.MockTransport``): one update loop for
notifications and the hub, chats the bot was added to, posts (send, pin, edit, delete,
429, scheduled), broadcasts, incoming files and the token never reaching logs.
No real Telegram: every request goes to the fake below."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import clock
from app.core.db import utcnow
from app.core.models import AuditLog
from app.modules.athletes.models import Athlete
from app.modules.notifications import delivery
from app.modules.notifications.channels import TelegramChannel
from app.modules.notifications.models import NotificationPref
from app.modules.notifications.settings import NotifySettings
from app.modules.telegram_hub import bot as bot_mod
from app.modules.telegram_hub import worker
from app.modules.telegram_hub.bot import BotApi
from app.modules.telegram_hub.models import (
    TgBroadcast,
    TgBroadcastRecipient,
    TgChat,
    TgConversation,
    TgMessage,
    TgPost,
)
from tests.api.conftest_b import athlete, club, disable_module, set_level
from tests.conftest import COACH_PASSWORD, Seed

FAKE_TOKEN = "123:SECRET"  # not a real bot token; every call goes to the fake below
CHANNEL_ID = "-1001234567890"


class FakeTelegram:
    """Bot API stand-in: records calls, answers from per-method queues."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.replies: dict[str, list[tuple[int, dict[str, Any]]]] = {}
        self.updates: list[dict[str, Any]] = []
        self.files: dict[str, bytes] = {}
        self.fail_network = False
        self._next = 500

    def reply(self, method: str, status: int, payload: dict[str, Any]) -> None:
        self.replies.setdefault(method, []).append((status, payload))

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.fail_network:
            raise httpx.ConnectError(f"cannot reach {request.url}")
        path = request.url.path
        if "/file/bot" in path:
            return httpx.Response(200, content=self.files.get(path.rsplit("/", 1)[-1], b""))
        method = path.rsplit("/", 1)[-1]
        ctype = request.headers.get("content-type", "")
        body: dict[str, Any] = (
            {"multipart": True}
            if ctype.startswith("multipart")
            else json.loads(request.content or b"{}")
        )
        self.calls.append((method, body))
        if self.replies.get(method):
            status, payload = self.replies[method].pop(0)
            return httpx.Response(status, json=payload)
        if method == "getUpdates":
            offset = body.get("offset", 0)
            result = [u for u in self.updates if u["update_id"] >= offset]
            return httpx.Response(200, json={"ok": True, "result": result})
        if method in ("sendMessage", "sendPhoto", "sendDocument"):
            self._next += 1
            return httpx.Response(200, json={"ok": True, "result": {"message_id": self._next}})
        if method == "getFile":
            fid = body["file_id"]
            size = len(self.files.get(fid, b""))
            result = {"file_id": fid, "file_size": size, "file_path": f"docs/{fid}"}
            return httpx.Response(200, json={"ok": True, "result": result})
        if method == "getMe":
            return httpx.Response(
                200, json={"ok": True, "result": {"id": 42, "username": "club_bot"}}
            )
        if method == "getWebhookInfo":
            return httpx.Response(200, json={"ok": True, "result": {"url": ""}})
        if method == "getChat":
            result = {"id": int(body["chat_id"]), "type": "channel", "title": "Канал клубу"}
            return httpx.Response(200, json={"ok": True, "result": result})
        if method == "getChatMember":
            result = {
                "status": "administrator",
                "can_post_messages": True,
                "can_invite_users": True,
            }
            return httpx.Response(200, json={"ok": True, "result": result})
        if method == "createChatInviteLink":
            return httpx.Response(
                200, json={"ok": True, "result": {"invite_link": "https://t.me/+demo"}}
            )
        return httpx.Response(200, json={"ok": True, "result": True})

    def methods(self) -> list[str]:
        return [m for m, _ in self.calls]

    def sent(self, method: str = "sendMessage") -> list[dict[str, Any]]:
        return [b for m, b in self.calls if m == method]

    def channel(self) -> TelegramChannel:
        client = httpx.Client(transport=httpx.MockTransport(self.handler))
        return TelegramChannel(FAKE_TOKEN, api_url="https://api.test", client=client)


@pytest.fixture
def tg(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeTelegram]:
    fake = FakeTelegram()
    clock = [1000.0]

    def fake_sleep(seconds: float) -> None:
        clock[0] += max(seconds, 0.001)

    monkeypatch.setattr(bot_mod, "transport", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(bot_mod, "sleep", fake_sleep)
    monkeypatch.setattr(worker, "launcher", lambda fn: None)  # the tests run the worker
    bot_mod.reset_limiter()
    bot_mod.limiter().clock = lambda: clock[0]
    yield fake
    bot_mod.reset_limiter()


def live_bot() -> BotApi:
    return BotApi(FAKE_TOKEN, api_url="https://api.test", dry_run=False)


def run(db: Session, now: datetime | None = None) -> dict[str, int]:
    db.expire_all()
    stats = worker.process(db, live_bot(), now or utcnow() + timedelta(seconds=1))
    db.expire_all()
    return stats


def poll(db: Session, tg: FakeTelegram) -> int:
    s = NotifySettings(dry_run=False, _env_file=None, telegram_bot_token=FAKE_TOKEN)  # type: ignore[call-arg]
    db.expire_all()  # the poll runs in its own session in production
    return delivery.telegram_poll(db, s, tg.channel())


def test_widget_records_empty_poll_but_not_network_failure(
    admin_client: TestClient,
    coach_client: TestClient,
    db: Session,
    tg: FakeTelegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.modules.notifications.telegram import last_successful_poll
    from app.modules.telegram_hub import router

    settings = NotifySettings(telegram_bot_token=FAKE_TOKEN)
    monkeypatch.setattr(router, "get_notify_settings", lambda: settings)
    assert last_successful_poll(db) is None
    assert "data-tg-poll" in admin_client.get("/").text
    assert "data-tg-poll" not in coach_client.get("/").text
    when = datetime(2026, 1, 17, 12, tzinfo=UTC)
    delivery.telegram_poll(db, settings, tg.channel(), now=when)
    assert last_successful_poll(db) == when
    tg.fail_network = True
    poll(db, tg)
    assert last_successful_poll(db) == when
    page = admin_client.get("/").text
    assert "2026" in page.split("data-tg-poll>", 1)[1].split("</p>", 1)[0]
    assert FAKE_TOKEN not in page


def make_chat(db: Session, seed: Seed, **kw: Any) -> TgChat:
    values: dict[str, Any] = {
        "club_id": seed.club.id,
        "chat_id": CHANNEL_ID,
        "kind": "channel",
        "title": "Канал клубу",
        "status": "active",
        "can_post": True,
        "can_pin": True,
        "can_invite": True,
        "checked_at": utcnow(),
        **kw,
    }
    chat = TgChat(**values)
    db.add(chat)
    db.commit()
    return chat


def private(update_id: int, chat_id: int, text: str = "", **extra: Any) -> dict[str, Any]:
    msg = {
        "message_id": update_id,
        "chat": {"id": chat_id, "type": "private"},
        "from": {"id": chat_id, "first_name": "Олена", "username": f"u{chat_id}"},
        "date": 0,
        **({"text": text} if text else {}),
        **extra,
    }
    return {"update_id": update_id, "message": msg}


# ---- one update loop for both handlers ------------------------------------------------


def test_one_poll_dispatches_to_notifications_and_hub(
    coach_client: TestClient, admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    code = coach_client.post(
        "/api/v1/notifications/telegram/link", json={"current_password": COACH_PASSWORD}
    ).json()["code"]
    tg.updates = [
        private(1, 777, f"/start {code}"),  # notifications links the coach
        private(2, 4242, "Добрий день! Коли тренування?"),  # the hub stores the message
        private(3, 555, "/start WRONG"),  # nobody knows the code
    ]
    assert poll(db, tg) == 1
    allowed = next(b for m, b in tg.calls if m == "getUpdates")["allowed_updates"]
    assert {"message", "channel_post", "my_chat_member"} <= set(allowed)
    replies = {b["chat_id"]: b["text"] for b in tg.sent()}
    assert "Готово" in replies[777] and "недійсний" in replies[555]
    assert 4242 not in replies  # an ordinary message gets no automatic answer
    pref = db.scalars(
        select(NotificationPref).where(NotificationPref.user_id == seed.coach.id)
    ).one()
    assert pref.telegram_chat_id == "777"
    conv = db.scalars(select(TgConversation).where(TgConversation.chat_id == "4242")).one()
    assert conv.unread == 1 and conv.entity_type is None and conv.name == "Олена"
    assert db.scalars(select(TgConversation).where(TgConversation.chat_id == "777")).all() == []

    # The linked coach writes to the bot: the conversation is linked to the user.
    tg.updates = [private(4, 777, "Я буду на зборах")]
    poll(db, tg)
    conv = db.scalars(select(TgConversation).where(TgConversation.chat_id == "777")).one()
    assert (conv.entity_type, conv.entity_id, conv.link_source) == (
        "user",
        seed.coach.id,
        "notifications",
    )
    listed = admin_client.get("/api/v1/telegram/conversations").json()
    assert {c["name"] for c in listed} == {"Олена"} or len(listed) == 2
    assert admin_client.get("/api/v1/telegram/unread").json() == {"count": 2}


def test_my_chat_member_makes_a_pending_chat_the_admin_confirms(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    added = {
        "chat": {"id": int(CHANNEL_ID), "type": "channel", "title": "Новини клубу"},
        "from": {"id": 9},
        "new_chat_member": {"status": "administrator", "can_post_messages": True},
    }
    tg.updates = [{"update_id": 1, "my_chat_member": added}]
    poll(db, tg)
    chats = admin_client.get("/api/v1/telegram/chats").json()
    assert [(c["title"], c["status"], c["can_post"]) for c in chats] == [
        ("Новини клубу", "pending", True)
    ]
    assert "Чати чекають підтвердження: 1" in admin_client.get("/").text
    # Not confirmed yet: nobody may post there.
    r = admin_client.post("/api/v1/telegram/posts", json={"chat_id": chats[0]["id"], "text": "x"})
    assert r.status_code == 403
    r = admin_client.post(f"/api/v1/telegram/chats/{chats[0]['id']}/confirm")
    assert r.status_code == 202 and r.json()["status"] == "active"

    removed = {**added, "new_chat_member": {"status": "kicked"}}
    tg.updates = [{"update_id": 2, "my_chat_member": removed}]
    poll(db, tg)
    chats = admin_client.get("/api/v1/telegram/chats").json()
    assert [c["status"] for c in chats] == ["removed"]  # the admin still sees it, greyed out
    audit = db.scalars(select(AuditLog).where(AuditLog.entity_type == "tg_chat")).all()
    assert audit and all(CHANNEL_ID not in (a.summary or "") for a in audit)


def test_admin_adds_a_chat_and_the_worker_checks_rights(
    admin_client: TestClient, db: Session, tg: FakeTelegram, seed: Seed
) -> None:
    r = admin_client.post("/api/v1/telegram/chats", json={"chat": CHANNEL_ID})
    assert r.status_code == 201, r.text
    assert admin_client.post("/api/v1/telegram/chats", json={"chat": CHANNEL_ID}).status_code == 422
    run(db)
    assert {"getChat", "getChatMember"} <= set(tg.methods())
    chat = admin_client.get(f"/api/v1/telegram/chats/{r.json()['id']}").json()
    assert chat["can_post"] is True and chat["title"] == "Канал клубу"
    r = admin_client.post(f"/api/v1/telegram/chats/{chat['id']}/invite")
    run(db)
    assert admin_client.get(f"/api/v1/telegram/chats/{chat['id']}").json()["invite_link"] == (
        "https://t.me/+demo"
    )
    admin_client.post("/api/v1/telegram/status/check")
    run(db)
    status = admin_client.get("/api/v1/telegram/status").json()["status"]
    assert status["username"] == "club_bot" and not status["webhook"]


# ---- posts -----------------------------------------------------------------------------


def test_post_is_sent_pinned_edited_and_deleted(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    chat = make_chat(db, seed, post_roles=["coach"])
    assert set_level(admin_client, seed, "telegram", "write") == 204
    body = {
        "chat_id": chat.id,
        "text": "<b>Збори</b> о 9:00 <script>x</script>",
        "pin": True,
        "silent": True,
    }
    r = coach_client.post("/api/v1/telegram/posts", json=body)
    assert r.status_code == 201, r.text
    post_id = r.json()["id"]
    assert run(db)["posts"] == 1
    sent = tg.sent()[0]
    assert sent["parse_mode"] == "HTML" and sent["disable_notification"] is True
    assert sent["text"] == "<b>Збори</b> о 9:00 &lt;script&gt;x&lt;/script&gt;"
    assert "pinChatMessage" in tg.methods()
    post = coach_client.get(f"/api/v1/telegram/posts/{post_id}").json()
    assert post["status"] == "sent" and post["message_id"] == 501

    r = coach_client.patch(
        f"/api/v1/telegram/posts/{post_id}", json={"text": "<i>Збори о 10:00</i>"}
    )
    assert r.json()["pending_action"] == "edit"
    run(db)
    edit = tg.sent("editMessageText")[0]
    assert edit["message_id"] == 501 and edit["text"] == "<i>Збори о 10:00</i>"
    assert coach_client.get(f"/api/v1/telegram/posts/{post_id}").json()["edited_at"]

    assert coach_client.delete(f"/api/v1/telegram/posts/{post_id}").status_code == 403
    assert admin_client.delete(f"/api/v1/telegram/posts/{post_id}").status_code == 200
    run(db)
    assert tg.sent("deleteMessage")[0]["message_id"] == 501
    assert admin_client.get(f"/api/v1/telegram/posts/{post_id}").json()["status"] == "deleted"
    actions = {
        a.action for a in db.scalars(select(AuditLog).where(AuditLog.entity_type == "tg_post"))
    }
    assert {"telegram_post_created", "telegram_post_edited", "telegram_post_deleted"} <= actions


def test_429_waits_for_retry_after_then_sends(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    chat = make_chat(db, seed)
    tg.reply(
        "sendMessage",
        429,
        {"ok": False, "description": "Too Many Requests", "parameters": {"retry_after": 7}},
    )
    post_id = admin_client.post(
        "/api/v1/telegram/posts", json={"chat_id": chat.id, "text": "Привіт"}
    ).json()["id"]
    now = utcnow() + timedelta(seconds=1)
    assert run(db, now)["errors"] == 1
    post = db.get(TgPost, post_id)
    assert post is not None and post.status == "failed" and post.last_error.startswith("429")
    nxt = (
        post.next_attempt_at.replace(tzinfo=UTC)
        if post.next_attempt_at.tzinfo is None
        else post.next_attempt_at
    )
    assert timedelta(seconds=6) < nxt - now <= timedelta(seconds=8)
    assert run(db, now + timedelta(seconds=3))["posts"] == 0  # too early
    bot_mod.limiter().clock = lambda: 5000.0  # the 7 s pause of the limiter is over too
    assert run(db, now + timedelta(seconds=8))["posts"] == 1
    assert admin_client.get(f"/api/v1/telegram/posts/{post_id}").json()["status"] == "sent"


def test_permanent_error_stops_and_retry_resends(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    chat = make_chat(db, seed)
    tg.reply("sendMessage", 403, {"ok": False, "description": "Forbidden: bot is not a member"})
    post_id = admin_client.post(
        "/api/v1/telegram/posts", json={"chat_id": chat.id, "text": "x"}
    ).json()["id"]
    run(db)
    assert admin_client.get(f"/api/v1/telegram/posts/{post_id}").json()["status"] == "error"
    run(db, utcnow() + timedelta(days=1))
    assert len(tg.sent()) == 1  # no more attempts by itself
    admin_client.post(f"/api/v1/telegram/posts/{post_id}/retry")
    run(db)
    assert admin_client.get(f"/api/v1/telegram/posts/{post_id}").json()["status"] == "sent"


def test_scheduled_post_goes_out_at_its_time(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram, settings: Any
) -> None:
    chat = make_chat(db, seed)
    # The time is typed as the club's wall clock and compared with the real one.
    zone = clock.club_timezone(db, seed.club.id)
    local = (utcnow().astimezone(zone) + timedelta(days=1)).replace(second=0, microsecond=0)
    r = admin_client.post(
        "/api/v1/telegram/posts",
        json={
            "chat_id": chat.id,
            "text": "Нагадування",
            "scheduled_at": local.strftime("%Y-%m-%dT%H:%M"),
        },
    )
    assert r.status_code == 201 and r.json()["status"] == "scheduled"
    run(db)
    assert tg.sent() == []
    run(db, local.astimezone(UTC) + timedelta(seconds=5))
    assert len(tg.sent()) == 1
    assert admin_client.get(f"/api/v1/telegram/posts/{r.json()['id']}").json()["status"] == "sent"
    past = admin_client.post(
        "/api/v1/telegram/posts",
        json={"chat_id": chat.id, "text": "x", "scheduled_at": "2030-13-01T10:00"},
    )
    assert past.status_code == 422


def test_group_limit_keeps_extra_posts_for_the_next_run(
    admin_client: TestClient,
    seed: Seed,
    db: Session,
    tg: FakeTelegram,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chat = make_chat(db, seed, chat_id="-100777", kind="supergroup")
    bot_mod.limiter().per_group_minute = 2
    for i in range(3):
        admin_client.post("/api/v1/telegram/posts", json={"chat_id": chat.id, "text": f"№{i}"})
    assert run(db)["posts"] == 2
    statuses = sorted(p["status"] for p in admin_client.get("/api/v1/telegram/posts").json())
    assert statuses == ["queued", "sent", "sent"]


def test_post_with_document_upload_and_template_fill(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    chat = make_chat(db, seed)
    page = admin_client.get(
        f"/telegram/posts/new?chat={chat.id}&template=training_cancelled&fill=1&date=12.01&time=18:00&note=<b>"
    )
    assert page.status_code == 200
    assert (
        "&lt;b&gt;Тренування скасовано&lt;/b&gt;" in page.text
    )  # filled, shown escaped in the textarea
    assert "&amp;lt;b&amp;gt;" in page.text  # the user's own "<b>" stays text
    r = admin_client.post(
        "/telegram/posts",
        data={"chat_id": chat.id, "text": "Розклад"},
        files={"file": ("розклад.pdf", b"%PDF-1.4 demo", "application/pdf")},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    run(db)
    assert "sendDocument" in tg.methods()
    big = b"x" * (21 * 1024 * 1024)
    r = admin_client.post(
        "/telegram/posts",
        data={"chat_id": chat.id, "text": "x"},
        files={"file": ("big.bin", big, "application/octet-stream")},
    )
    assert r.status_code == 422
    assert "data-error-summary" in r.text and 'href="#f-file"' in r.text
    assert 'aria-invalid="true" aria-describedby="file-error"' in r.text


# ---- conversations, link codes and files ----------------------------------------------


def test_link_code_reply_and_incoming_files(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    club_id = club(admin_client, "Клуб А")
    athlete_id = athlete(admin_client, "Коваль", club_id)
    code = admin_client.post(
        "/api/v1/telegram/link-codes", json={"entity_type": "athlete", "entity_id": athlete_id}
    ).json()["code"]
    assert re.fullmatch(r"[A-Z2-7]{16}", code)
    small, large = "f-small", "f-large"
    tg.files[small] = b"%PDF small"
    tg.updates = [
        private(1, 31, f"/start {code}"),
        private(
            2, 31, "", document={"file_id": small, "file_name": "довідка.pdf", "file_size": 10}
        ),
        private(
            3,
            31,
            "",
            document={"file_id": large, "file_name": "video.mp4", "file_size": 50 * 1024 * 1024},
        ),
        private(4, 32, f"/start {code}"),  # used already
    ]
    poll(db, tg)
    replies = {str(b["chat_id"]): b["text"] for b in tg.sent()}
    assert "Готово" in replies["31"] and "недійсний" in replies["32"]
    conv = db.scalars(select(TgConversation).where(TgConversation.chat_id == "31")).one()
    assert (conv.entity_type, conv.entity_id, conv.link_source) == ("athlete", athlete_id, "code")
    states = {m.media_name: m.media_state for m in db.scalars(select(TgMessage))}
    assert states == {"довідка.pdf": "pending", "video.mp4": "too_large"}

    run(db)
    msg = db.scalars(select(TgMessage).where(TgMessage.media_name == "довідка.pdf")).one()
    assert msg.media_state == "stored"
    r = admin_client.get(f"/telegram/messages/{msg.id}/file")
    assert r.status_code == 200 and r.content == b"%PDF small"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-disposition"].startswith("attachment")
    assert "getFile" in tg.methods() and not any(b.get("file_id") == large for _, b in tg.calls)

    r = admin_client.post(
        f"/api/v1/telegram/conversations/{conv.id}/messages", json={"text": "Отримали, дякуємо!"}
    )
    assert r.status_code == 202
    run(db)
    assert (
        tg.sent()[-1]
        == {
            "chat_id": "31",
            "text": "Отримали, дякуємо!",
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
        }
        or tg.sent()[-1]["text"] == "Отримали, дякуємо!"
    )
    data = admin_client.get(f"/api/v1/telegram/conversations/{conv.id}").json()
    assert [m["direction"] for m in data["messages"]][-1] == "out"
    assert data["messages"][-1]["status"] == "sent"


def test_shared_phone_links_only_an_exact_single_match(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    club_id = club(admin_client, "Клуб А")
    a = athlete(admin_client, "Мельник", club_id)
    assert (
        admin_client.patch(f"/api/v1/athletes/{a}", json={"phone": "+380501112233"}).status_code
        == 200
    )
    contact = {"phone_number": "380501112233", "user_id": 61, "first_name": "Олена"}
    tg.updates = [private(1, 61, "", contact=contact)]
    poll(db, tg)
    conv = db.scalars(select(TgConversation).where(TgConversation.chat_id == "61")).one()
    assert (conv.entity_type, conv.entity_id, conv.link_source) == ("athlete", a, "phone")
    # Someone else's number is not taken from a contact card.
    other = {"phone_number": "380501112233", "user_id": 999}
    tg.updates = [private(2, 62, "", contact=other)]
    poll(db, tg)
    conv = db.scalars(select(TgConversation).where(TgConversation.chat_id == "62")).one()
    assert conv.entity_type is None


def test_parent_phone_links_the_guardian_and_unlinks_when_it_goes(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    club_id = club(admin_client, "Клуб А")
    a = athlete(admin_client, "Мельник", club_id)
    mum = {"name": "Олена Мельник", "relation": "mother", "phone": "+380501110001"}
    dad = {"name": "Петро Мельник", "relation": "father", "phone": "+380501110002"}
    r = admin_client.patch(f"/api/v1/athletes/{a}", json={"parents": [mum, dad]})
    assert r.status_code == 200, r.text

    def share(update_id: int, chat_id: int, phone: str) -> TgConversation:
        contact = {"phone_number": phone, "user_id": chat_id, "first_name": "Хтось"}
        tg.updates = [private(update_id, chat_id, "", contact=contact)]
        poll(db, tg)
        db.expire_all()
        return db.scalars(
            select(TgConversation).where(TgConversation.chat_id == str(chat_id))
        ).one()

    conv = share(1, 71, "380501110002")
    assert (conv.entity_type, conv.entity_id, conv.link_source) == ("guardian", a, "phone")
    # The athlete's Telegram block names the person whose number linked the chat.
    page = admin_client.get(f"/athletes/{a}").text
    assert 'text-muted">· Петро Мельник</span>' in page

    # The second entry is removed: its chat loses the link, the mother's stays.
    other = share(2, 72, "380501110001")
    assert other.entity_type == "guardian"
    r = admin_client.patch(f"/api/v1/athletes/{a}", json={"parents": [mum]})
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(TgConversation, conv.id).entity_type is None
    assert db.get(TgConversation, other.id).entity_id == a
    unlinked = db.scalars(
        select(AuditLog).where(
            AuditLog.action == "telegram_conversation_unlinked", AuditLog.entity_id == conv.id
        )
    ).all()
    assert len(unlinked) == 1
    # A removed entry's number links nobody any more.
    assert share(3, 73, "380501110002").entity_type is None

    # The mother's phone changes: her chat loses the link too.
    r = admin_client.patch(
        f"/api/v1/athletes/{a}", json={"parents": [{**mum, "phone": "+380501110009"}]}
    )
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(TgConversation, other.id).entity_type is None


def test_group_messages_are_stored_only_when_enabled(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    chat = make_chat(db, seed, chat_id="-100555", kind="supergroup", title="Група")
    msg = {
        "message_id": 1,
        "chat": {"id": -100555, "type": "supergroup"},
        "from": {"id": 5, "first_name": "Ія"},
        "text": "Привіт",
    }
    tg.updates = [{"update_id": 1, "message": msg}]
    poll(db, tg)
    assert db.scalars(select(TgMessage)).all() == []
    r = admin_client.patch(f"/api/v1/telegram/chats/{chat.id}", json={"store_messages": True})
    assert r.status_code == 200 and r.json()["store_messages"] is True, r.text
    tg.updates = [{"update_id": 2, "message": {**msg, "message_id": 2}}]
    poll(db, tg)
    assert [m.text for m in db.scalars(select(TgMessage))] == ["Привіт"]


# ---- broadcasts ------------------------------------------------------------------------


def _linked(db: Session, seed: Seed, athlete_id: str, chat_id: str, **kw: Any) -> TgConversation:
    conv = TgConversation(
        club_id=seed.club.id,
        chat_id=chat_id,
        name=chat_id,
        entity_type="athlete",
        entity_id=athlete_id,
        **kw,
    )
    db.add(conv)
    db.commit()
    return conv


def test_broadcast_preview_progress_opt_out_and_cancel(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    club_id = club(admin_client, "Клуб А")
    ids = [
        athlete(admin_client, name, club_id)
        for name in ("Антоненко", "Бондар", "Василенко", "Гнатюк")
    ]
    _linked(db, seed, ids[0], "101")
    _linked(db, seed, ids[1], "102")
    stop = _linked(db, seed, ids[2], "103")
    # Гнатюк has no Telegram.
    pv = admin_client.post(
        "/api/v1/telegram/broadcasts/preview", json={"kind": "member_club", "ref": club_id}
    ).json()
    assert (pv["recipients"], pv["without_telegram"]) == (3, 1)
    page = admin_client.get(f"/telegram/broadcasts/new?kind=member_club&ref={club_id}").text
    assert "Отримувачів: 3. Без Telegram: 1." in page

    r = admin_client.post(
        "/api/v1/telegram/broadcasts",
        json={"kind": "member_club", "ref": club_id, "text": "Збори <b>в суботу</b>"},
    )
    assert r.status_code == 201, r.text
    b_id = r.json()["id"]
    stop.opted_out = True  # /stop after the broadcast was created
    db.commit()
    tg.reply(
        "sendMessage", 403, {"ok": False, "description": "Forbidden: bot was blocked by the user"}
    )
    run(db)
    data = admin_client.get(f"/api/v1/telegram/broadcasts/{b_id}").json()
    statuses = sorted(r["status"] for r in data["recipients"])
    assert statuses == ["error", "sent", "skipped"]
    assert data["broadcast"]["status"] == "done"
    assert (data["broadcast"]["sent"], data["broadcast"]["failed"]) == (1, 1)
    assert all(b["text"] == "Збори <b>в суботу</b>" for b in tg.sent())

    r = admin_client.post(
        "/api/v1/telegram/broadcasts", json={"kind": "member_club", "ref": club_id, "text": "Друга"}
    )
    second = r.json()["id"]
    assert (
        admin_client.post(f"/api/v1/telegram/broadcasts/{second}/cancel").json()["status"]
        == "cancelled"
    )
    before = len(tg.sent())
    run(db)
    assert len(tg.sent()) == before
    rows = db.scalars(
        select(TgBroadcastRecipient).where(TgBroadcastRecipient.broadcast_id == second)
    ).all()
    assert {r.status for r in rows} == {"cancelled"}
    # On a phone the hidden author and progress columns fold under the date.
    folds = re.findall(r"data-phone-fold>(.*?)</td>", admin_client.get("/telegram/broadcasts").text)
    assert len(folds) == 2 and all(">Admin<" in f and "Хід розсилки: " in f for f in folds), folds
    audit = db.scalars(select(AuditLog).where(AuditLog.entity_type == "tg_broadcast")).all()
    assert audit and all(
        "суботу" not in (a.summary or "") and "101" not in (a.summary or "") for a in audit
    )


def test_broadcast_without_text_asks_for_the_text_not_a_file(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    # The broadcast form has no file field: the error must not suggest adding one.
    club_id = club(admin_client, "Клуб Б")
    _linked(db, seed, athlete(admin_client, "Дмитренко", club_id), "201")
    r = admin_client.post(
        "/api/v1/telegram/broadcasts", json={"kind": "member_club", "ref": club_id, "text": " "}
    )
    assert r.status_code == 422, r.text
    assert r.json()["errors"]["text"] == "telegram_hub.error.broadcast_text_required"
    page = admin_client.post(
        "/telegram/broadcasts", data={"kind": "member_club", "ref": club_id, "text": ""}
    ).text
    assert "Введіть текст повідомлення." in page
    assert "додайте файл" not in page


# ---- token, module toggle, dry run -----------------------------------------------------


def test_token_never_reaches_logs_or_errors(
    admin_client: TestClient,
    seed: Seed,
    db: Session,
    tg: FakeTelegram,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    chat = make_chat(db, seed)
    tg.reply(
        "sendMessage", 400, {"ok": False, "description": f"Bad Request: token {FAKE_TOKEN} wrong"}
    )
    first = admin_client.post(
        "/api/v1/telegram/posts", json={"chat_id": chat.id, "text": "a"}
    ).json()["id"]
    run(db)
    tg.fail_network = True
    second = admin_client.post(
        "/api/v1/telegram/posts", json={"chat_id": chat.id, "text": "b"}
    ).json()["id"]
    run(db)
    errors = [db.get(TgPost, i).last_error for i in (first, second)]  # type: ignore[union-attr]
    assert errors[0] and errors[1]
    assert all(FAKE_TOKEN not in (e or "") for e in errors)
    assert "SECRET" not in caplog.text
    assert "Немає зв&#39;язку з Telegram" in admin_client.get(f"/telegram/posts/{second}").text


def test_disabled_module_runs_nothing(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    chat = make_chat(db, seed)
    admin_client.post("/api/v1/telegram/posts", json={"chat_id": chat.id, "text": "x"})
    disable_module(admin_client, "telegram_hub")
    assert admin_client.get("/telegram").status_code == 404
    assert admin_client.get("/api/v1/telegram/chats").status_code == 404
    run(db)
    assert tg.sent() == []
    tg.updates = [
        private(1, 71, "Привіт"),
        {
            "update_id": 2,
            "my_chat_member": {
                "chat": {"id": -1009, "type": "channel"},
                "new_chat_member": {"status": "administrator"},
            },
        },
    ]
    poll(db, tg)
    assert db.scalars(select(TgConversation)).all() == []
    assert db.scalars(select(TgChat).where(TgChat.chat_id == "-1009")).all() == []


def test_dry_run_sends_nothing_but_marks_sent(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    chat = make_chat(db, seed)
    post_id = admin_client.post(
        "/api/v1/telegram/posts", json={"chat_id": chat.id, "text": "x"}
    ).json()["id"]
    db.expire_all()
    worker.process(db, BotApi(FAKE_TOKEN, api_url="https://api.test", dry_run=True))
    db.expire_all()
    assert tg.calls == []
    assert admin_client.get(f"/api/v1/telegram/posts/{post_id}").json()["status"] == "sent"
    b = db.scalars(select(TgBroadcast)).all()
    assert b == []


def test_hub_is_off_while_notifications_is_off(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    chat = make_chat(db, seed)
    admin_client.post("/api/v1/telegram/posts", json={"chat_id": chat.id, "text": "x"})
    disable_module(admin_client, "notifications")
    assert admin_client.get("/telegram").status_code == 404
    assert admin_client.get("/api/v1/telegram/posts").status_code == 404
    run(db)
    assert tg.sent() == []


def test_registry_without_notifications_still_loads() -> None:
    from app.core.config import DEFAULT_MODULES
    from app.core.modules.registry import ModuleRegistry

    reg = ModuleRegistry()
    # The broadcasts use the notifications' queue and cannot be installed without it; the
    # polls are a kind of broadcast.
    gone = ("app.modules.notifications", "app.modules.broadcast", "app.modules.polls")
    reg.load([m for m in DEFAULT_MODULES if m not in gone])
    assert "telegram_hub" in reg and "notifications" not in reg


# ---- robustness (review fixes) ---------------------------------------------------------------


def test_username_chat_merges_into_the_row_the_club_already_has(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    pending = make_chat(db, seed, status="pending", can_post=False)  # the bot was added earlier
    r = admin_client.post("/api/v1/telegram/chats", json={"chat": "@club_channel"})
    assert r.status_code == 201, r.text
    tg.reply(
        "getChat",
        200,
        {"ok": True, "result": {"id": int(CHANNEL_ID), "type": "channel", "title": "Club"}},
    )
    other = make_chat(db, seed, chat_id="-100777", title="Other")
    post_id = admin_client.post(
        "/api/v1/telegram/posts", json={"chat_id": other.id, "text": "still goes out"}
    ).json()["id"]
    run(db)
    rows = db.scalars(select(TgChat).where(TgChat.chat_id == CHANNEL_ID)).all()
    assert [(c.id, c.status) for c in rows] == [(pending.id, "active")]
    assert db.scalar(select(TgChat).where(TgChat.chat_id == "@club_channel")) is None
    # Sending is not blocked by the chat check.
    assert admin_client.get(f"/api/v1/telegram/posts/{post_id}").json()["status"] == "sent"


def test_chat_of_another_club_cannot_be_registered(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    from app.core.models import Club

    foreign = Club(name="Other club", slug="other-club")
    db.add(foreign)
    db.commit()
    db.add(
        TgChat(
            club_id=foreign.id,
            chat_id=CHANNEL_ID,
            kind="channel",
            title="Theirs",
            status="active",
            can_post=True,
        )
    )
    db.commit()
    r = admin_client.post("/api/v1/telegram/chats", json={"chat": CHANNEL_ID})
    assert r.status_code == 422 and r.json()["errors"]["chat"] == "telegram_hub.error.chat_taken"
    # By @name the job finds out and refuses.
    r = admin_client.post("/api/v1/telegram/chats", json={"chat": "@their_channel"})
    assert r.status_code == 201
    tg.reply(
        "getChat",
        200,
        {"ok": True, "result": {"id": int(CHANNEL_ID), "type": "channel", "title": "Theirs"}},
    )
    run(db)
    mine = db.get(TgChat, r.json()["id"])
    assert mine is not None
    assert (mine.status, mine.can_post, mine.last_error) == (
        "removed",
        False,
        "telegram_hub.error.chat_taken",
    )


def test_lost_answer_is_not_resent_and_stale_sending_is_recovered(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    chat = make_chat(db, seed)
    real = tg.handler

    def timeout_on_send(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sendMessage"):
            raise httpx.ReadTimeout("no answer")
        return real(request)

    bot_mod.transport = httpx.MockTransport(timeout_on_send)
    first = admin_client.post(
        "/api/v1/telegram/posts", json={"chat_id": chat.id, "text": "one"}
    ).json()["id"]
    run(db)
    post = db.get(TgPost, first)
    assert post is not None
    assert (post.status, post.last_error) == ("error", "telegram_hub.error.unconfirmed")
    run(db, utcnow() + timedelta(days=1))
    bot_mod.transport = httpx.MockTransport(tg.handler)
    run(db, utcnow() + timedelta(days=1))
    assert tg.sent() == []  # never repeated by itself

    second = admin_client.post(
        "/api/v1/telegram/posts", json={"chat_id": chat.id, "text": "two"}
    ).json()["id"]
    row = db.get(TgPost, second)
    assert row is not None
    row.status = "sending"  # the process died in the middle of a send
    row.next_attempt_at = utcnow() - timedelta(hours=1)
    db.commit()
    run(db)
    db.refresh(row)
    assert (row.status, row.last_error) == ("error", "telegram_hub.error.unconfirmed")
    assert tg.sent() == []
    admin_client.post(f"/api/v1/telegram/posts/{second}/retry")
    run(db)
    assert [b["text"] for b in tg.sent()] == ["two"]


def test_unexpected_error_marks_the_post_and_the_rest_goes_out(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    chat = make_chat(db, seed)
    ids = [
        admin_client.post("/api/v1/telegram/posts", json={"chat_id": chat.id, "text": t}).json()[
            "id"
        ]
        for t in ("bad", "good")
    ]
    tg.reply("sendMessage", 200, {"ok": True, "result": {"no_message_id": True}})
    run(db)
    statuses = [admin_client.get(f"/api/v1/telegram/posts/{i}").json()["status"] for i in ids]
    assert statuses == ["error", "sent"]


def test_post_taken_by_another_worker_is_not_sent_twice(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    chat = make_chat(db, seed)
    post_id = admin_client.post(
        "/api/v1/telegram/posts", json={"chat_id": chat.id, "text": "once"}
    ).json()["id"]
    assert worker._claim(db, TgPost, post_id, utcnow()) is True  # another process took it
    assert worker._claim(db, TgPost, post_id, utcnow()) is False
    run(db)
    assert tg.sent() == []


def test_broadcast_cancelled_during_a_run_stops_at_once(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    club_id = club(admin_client, "\u041a\u043b\u0443\u0431")
    for n, name in enumerate(("A", "B", "C")):
        _linked(db, seed, athlete(admin_client, f"Athlete{name}", club_id), str(201 + n))
    b_id = admin_client.post(
        "/api/v1/telegram/broadcasts", json={"kind": "member_club", "ref": club_id, "text": "x"}
    ).json()["id"]
    real = tg.handler

    def cancel_after_first(request: httpx.Request) -> httpx.Response:
        resp = real(request)
        if request.url.path.endswith("/sendMessage") and len(tg.sent()) == 1:
            assert (
                admin_client.post(f"/api/v1/telegram/broadcasts/{b_id}/cancel").status_code == 200
            )
        return resp

    bot_mod.transport = httpx.MockTransport(cancel_after_first)
    run(db)
    assert len(tg.sent()) == 1
    data = admin_client.get(f"/api/v1/telegram/broadcasts/{b_id}").json()
    assert data["broadcast"]["status"] == "cancelled"
    assert sorted(r["status"] for r in data["recipients"]) == ["cancelled", "cancelled", "sent"]


def test_incoming_file_with_odd_name_does_not_block_downloads(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    conv = TgConversation(club_id=seed.club.id, chat_id="301", name="X")
    db.add(conv)
    db.flush()
    for n, name in enumerate(("document", "backup.sqlite3", None)):
        tg.files[f"f{n}"] = b"data-%d" % n
        db.add(
            TgMessage(
                club_id=seed.club.id,
                conversation_id=conv.id,
                direction="in",
                created_at=utcnow(),
                text="",
                media_kind="document",
                media_file_id=f"f{n}",
                media_name=name,
                media_state="pending",
            )
        )
    db.add(
        TgMessage(
            club_id=seed.club.id,
            conversation_id=conv.id,
            direction="in",
            created_at=utcnow(),
            text="",
            media_kind="document",
            media_file_id=None,
            media_state="pending",
        )
    )
    db.commit()
    assert run(db)["media"] == 3
    states = sorted(m.media_state for m in db.scalars(select(TgMessage)))
    assert states == ["error", "stored", "stored", "stored"]


def test_template_text_is_escaped_once_and_tags_are_normalised() -> None:
    from app.modules.telegram_hub.bot import clean_html, esc

    filled = f"<b>{esc(chr(1052) + chr(1072) + chr(1088) + chr(39) + 'x Kids & Co')}</b>"
    assert clean_html(filled) == filled  # the composer round trip does not escape again
    assert clean_html("1 < 2 & <B>bold") == "1 &lt; 2 &amp; <b>bold</b>"


def test_person_known_in_two_clubs_writes_to_one_inbox(
    admin_client: TestClient, seed: Seed, db: Session, tg: FakeTelegram
) -> None:
    from app.core.models import Club

    other = Club(name="Other club", slug="other-club")
    db.add(other)
    db.commit()
    old = TgConversation(club_id=seed.club.id, chat_id="401", name="P")
    recent = TgConversation(club_id=other.id, chat_id="401", name="P")
    db.add_all([old, recent])
    db.commit()
    db.execute(
        TgConversation.__table__.update()
        .where(TgConversation.id == old.id)
        .values(updated_at=utcnow() - timedelta(days=3))
    )
    db.commit()
    tg.updates.append(private(1, 401, "private words"))
    poll(db, tg)
    rows = db.scalars(select(TgMessage).where(TgMessage.direction == "in")).all()
    assert [(m.club_id, m.text) for m in rows] == [(other.id, "private words")]
    # /stop still applies everywhere.
    tg.updates.append(private(2, 401, "/stop"))
    poll(db, tg)
    db.expire_all()
    assert {c.opted_out for c in db.scalars(select(TgConversation))} == {True}


def test_empty_lists_offer_the_next_step(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, tg: FakeTelegram
) -> None:
    assert "data-empty-actions" in admin_client.get("/telegram/posts").text
    found = admin_client.get("/telegram?q=nobody").text
    assert "data-empty-reset" in found and "Розмов за цими умовами немає." in found
    assert "data-empty-reset" not in admin_client.get("/telegram").text
    assert set_level(admin_client, seed, "telegram", "read") == 204
    assert "data-empty-actions" not in coach_client.get("/telegram/posts").text


def test_a_reader_leaves_the_messages_unread(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Зал", [seed.coach.id])
    a = athlete(admin_client, "Учень", home)
    conv = _linked(db, seed, a, "9001", unread=2)
    for resource in ("telegram", "athlete.core", "athlete.contacts"):
        assert set_level(admin_client, seed, resource, "read") == 204
    read = f"/api/v1/telegram/conversations/{conv.id}/read"
    assert coach_client.get(f"/telegram?c={conv.id}").status_code == 200
    assert coach_client.post(read).json()["unread"] == 2
    db.expire_all()
    assert db.get(TgConversation, conv.id).unread == 2
    assert set_level(admin_client, seed, "telegram", "write") == 204
    assert coach_client.get(f"/telegram?c={conv.id}").status_code == 200
    db.expire_all()
    assert db.get(TgConversation, conv.id).unread == 0


def test_photos_of_athletes_need_the_right_to_athletes(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Зал", [seed.coach.id])
    person = db.get(Athlete, athlete(admin_client, "Знімок", home))
    assert person is not None
    person.photo_key, person.consent_given = "photo-key.jpg", True
    chat = make_chat(db, seed, post_roles=["coach"])
    form = {"chat_id": chat.id, "text": "Вітаємо", "athlete_photo": person.id}
    assert set_level(admin_client, seed, "telegram", "write") == 204
    for level, seen, status in (("none", False, 422), ("read", True, 303)):
        assert set_level(admin_client, seed, "athlete.core", level) == 204
        page = coach_client.get("/telegram/posts/new")
        assert page.status_code == 200 and ("Знімок" in page.text) is seen
        r = coach_client.post("/telegram/posts", data=form, follow_redirects=False)
        assert r.status_code == status, r.text
