"""Shared helpers of the poll tests: a stand-in for the Bot API that knows polls and
buttons, and polls that went out with a real broadcast. Nothing leaves the test."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

import httpx
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.modules.notifications import delivery
from app.modules.notifications.channels import TelegramChannel
from app.modules.notifications.settings import NotifySettings
from app.modules.polls import jobs
from tests.api.broadcast_helpers import Post, at, send

OPTIONS = ["Понеділок", "Середа", "П'ятниця"]


class PollBot:
    """Records the calls; ``refuse[method]`` is the answer of a method that fails, or the
    error of the connection."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.refuse: dict[str, tuple[int, str] | type[httpx.TransportError]] = {}
        self.updates: list[dict[str, Any]] = []
        self._ids: Iterator[int] = iter(range(500, 10_000))

    def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        body = json.loads(request.content or b"{}")
        self.calls.append((method, body))
        if method in self.refuse:
            refusal = self.refuse[method]
            if not isinstance(refusal, tuple):
                raise refusal("no answer")
            status, text = refusal
            return httpx.Response(status, json={"ok": False, "description": text})
        result: Any = True
        if method == "getUpdates":
            result = [u for u in self.updates if u["update_id"] >= body.get("offset", 0)]
        elif method == "sendPoll":
            n = next(self._ids)
            result = {"message_id": n, "poll": {"id": f"tg-{n}"}}
        elif method == "sendMessage":
            result = {"message_id": next(self._ids)}
        return httpx.Response(200, json={"ok": True, "result": result})

    def channel(self) -> TelegramChannel:
        client = httpx.Client(transport=httpx.MockTransport(self.handler))
        return TelegramChannel("123:TEST", api_url="https://api.test", client=client)

    def sent(self, method: str) -> list[dict[str, Any]]:
        return [b for m, b in self.calls if m == method]

    def poll_id(self, n: int = 0) -> str:
        """Telegram's identifier of the n-th native poll sent."""
        polls = [i for i, (m, _) in enumerate(self.calls) if m in ("sendPoll", "sendMessage")]
        native = [k for k, i in enumerate(polls) if self.calls[i][0] == "sendPoll"]
        return f"tg-{500 + native[n]}"

    # ---- what people do in Telegram ----------------------------------------------------

    def _say(self, update: dict[str, Any]) -> None:
        self.updates.append({"update_id": len(self.updates) + 1, **update})

    def answers(self, tg_poll: str, user: int | str, *options: int) -> None:
        answer = {"poll_id": tg_poll, "user": {"id": int(user)}, "option_ids": [*options]}
        self._say({"poll_answer": answer})

    def presses(self, data: str, user: int | str, message_id: int = 500) -> None:
        query = {"id": "q1", "from": {"id": int(user)}, "data": data}
        self._say({"callback_query": query | {"message": {"message_id": message_id}}})


def tick(db: Session, bot: PollBot | None, now: datetime | None = None) -> None:
    """One run of the polls' job."""
    db.expire_all()
    jobs.run(db, bot.channel() if bot else None, now)
    db.expire_all()


def read_updates(db: Session, bot: PollBot, now: datetime | None = None) -> None:
    """One run of the job that reads what people did in Telegram."""
    settings = NotifySettings(  # type: ignore[call-arg]
        dry_run=False, _env_file=None, telegram_bot_token="123:TEST"
    )
    db.expire_all()
    delivery.telegram_poll(db, settings, bot.channel(), now)
    db.expire_all()


def question(**over: Any) -> dict[str, Any]:
    return {
        "question": "Коли зручно тренуватися?",
        "options": OPTIONS,
        "closes_at": at(utcnow() + timedelta(days=2)),
        **over,
    }


def ask(client: TestClient, ids: list[str], *, channels: Any = None, **poll: Any) -> str:
    """Send a broadcast with a poll to these athletes; the poll's id."""
    over = {"channels": channels} if channels else {}
    b = send(client, ids, message_type="poll", payload=question(**poll), **over)
    r = client.get("/api/v1/polls", params={"broadcast_id": b})
    assert r.status_code == 200, r.text
    return str(r.json()["id"])


def ask_in_chat(client: TestClient, db: Session, bot: PollBot, ids: list[str], **poll: Any) -> str:
    """The same, delivered: the text by the queue, then the poll by the job."""
    poll_id = ask(client, ids, **poll)
    Post(db).run()
    tick(db, bot)
    return poll_id


def results(client: TestClient, poll_id: str) -> dict[str, Any]:
    r = client.get(f"/api/v1/polls/{poll_id}/results")
    assert r.status_code == 200, r.text
    return dict(r.json())


def totals(client: TestClient, poll_id: str) -> list[tuple[int | None, int | None, int]]:
    """(cabinet, Telegram, total) per option."""
    found = results(client, poll_id)["options"]
    return [(o["cabinet"], o["telegram"], o["total"]) for o in found]


def vote(
    c: TestClient, athlete_id: str, poll_id: str, *choices: int, expect: int = 200
) -> dict[str, Any]:
    r = c.put(
        f"/api/v1/my/athletes/{athlete_id}/polls/{poll_id}/answer", json={"choices": [*choices]}
    )
    assert r.status_code == expect, r.text
    return dict(r.json())
