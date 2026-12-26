"""Telegram hub: who sees which conversations, chats and posts (no IDOR), consent for
names and photos in public posts, and the audit trail without chat ids or texts."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.models import AuditLog
from app.modules.athletes.models import Athlete
from app.modules.competitions.models import Result, Tournament
from app.modules.helpers.models import Helper
from app.modules.telegram_hub import worker
from app.modules.telegram_hub.models import TgChat, TgConversation, TgMessage
from tests.api.conftest_b import athlete, club, menu_with_tabs, set_level
from tests.conftest import Seed


@pytest.fixture(autouse=True)
def _no_worker(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(worker, "launcher", lambda fn: None)
    yield


def conv(
    db: Session, seed: Seed, chat_id: str, entity_type: str | None, entity_id: str | None
) -> TgConversation:
    row = TgConversation(
        club_id=seed.club.id,
        chat_id=chat_id,
        name=f"Чат {chat_id}",
        entity_type=entity_type,
        entity_id=entity_id,
        unread=1,
        last_text="секретний текст",
    )
    db.add(row)
    db.flush()
    db.add(
        TgMessage(
            club_id=seed.club.id,
            conversation_id=row.id,
            direction="in",
            created_at=utcnow(),
            text="секретний текст",
            media_kind="document",
            media_name="a.pdf",
            media_state="stored",
            media_key=f"{seed.club.id}/telegram/x.pdf",
        )
    )
    db.commit()
    return row


@pytest.fixture
def world(admin_client: TestClient, seed: Seed, db: Session) -> dict[str, Any]:
    mine = club(admin_client, "Мій клуб", [seed.coach.id])
    other = club(admin_client, "Чужий клуб")
    a_mine = athlete(admin_client, "Свій", mine)
    a_other = athlete(admin_client, "Чужий", other)
    helper = Helper(club_id=seed.club.id, owner_user_id=seed.admin.id, first_name="Ірина")
    db.add(helper)
    db.commit()
    assert set_level(admin_client, seed, "athlete.contacts", "read") == 204
    assert set_level(admin_client, seed, "telegram", "write") == 204
    return {
        "mine": conv(db, seed, "11", "athlete", a_mine),
        "guardian": conv(db, seed, "12", "guardian", a_mine),
        "other": conv(db, seed, "13", "athlete", a_other),
        "unlinked": conv(db, seed, "14", None, None),
        "user": conv(db, seed, "15", "user", seed.admin.id),
        "helper": conv(db, seed, "16", "helper", helper.id),
        "a_mine": a_mine,
        "a_other": a_other,
        "club_other": other,
    }


def names(client: TestClient) -> set[str]:
    return {c["name"] for c in client.get("/api/v1/telegram/conversations").json()}


def test_coach_sees_only_conversations_of_visible_athletes(
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
    db: Session,
    world: dict[str, Any],
) -> None:
    assert names(admin_client) == {f"Чат {i}" for i in range(11, 17)}
    assert names(coach_client) == {"Чат 11", "Чат 12"}
    assert coach_client.get("/api/v1/telegram/unread").json() == {"count": 2}
    world["mine"].username = "my_contact"
    world["other"].username = "other_contact"
    db.commit()
    conversation = coach_client.get(f"/telegram?c={world['mine'].id}").text
    assert 'data-copy="@my_contact"' in conversation and "other_contact" not in conversation
    for key in ("other", "unlinked", "user", "helper"):
        cid = world[key].id
        assert coach_client.get(f"/api/v1/telegram/conversations/{cid}").status_code == 404
        assert coach_client.get(f"/telegram?c={cid}").status_code == 404
        r = coach_client.post(f"/api/v1/telegram/conversations/{cid}/messages", json={"text": "x"})
        assert r.status_code == 404
        msg_id = db.scalars(select(TgMessage.id).where(TgMessage.conversation_id == cid)).one()
        assert coach_client.get(f"/telegram/messages/{msg_id}/file").status_code == 404
    page = coach_client.get("/telegram").text
    assert "1 непрочитане" in page and "непрочитаних" not in page  # the count agrees
    assert "Чат 13" not in page and "секретний" in page  # own conversations show their text
    # Linking to a person the coach cannot see is refused.
    r = coach_client.post(
        f"/api/v1/telegram/conversations/{world['mine'].id}/link",
        json={"entity_type": "athlete", "entity_id": world["a_other"]},
    )
    assert r.status_code == 422
    r = coach_client.post(
        "/api/v1/telegram/link-codes",
        json={"entity_type": "athlete", "entity_id": world["a_other"]},
    )
    assert r.status_code in (404, 422)
    people = coach_client.get("/telegram/people?q=чуж").text
    assert world["a_other"] not in people


def test_unlinked_viewers_and_contacts_level(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, world: dict[str, Any]
) -> None:
    r = admin_client.post(
        "/admin/telegram/settings",
        data={"unlinked_user_ids": [seed.coach.id]},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert names(coach_client) == {"Чат 11", "Чат 12", "Чат 14"}
    assert set_level(admin_client, seed, "athlete.contacts", "none") == 204
    assert names(coach_client) == {"Чат 14"}
    # The coach may not change who sees unlinked conversations.
    r = coach_client.post(
        "/admin/telegram/settings", data={"unlinked_user_ids": []}, follow_redirects=False
    )
    assert r.status_code in (403, 404)


def test_no_telegram_access_hides_everything(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, world: dict[str, Any]
) -> None:
    assert set_level(admin_client, seed, "telegram", "none") == 204
    assert 'href="/telegram"' not in menu_with_tabs(coach_client)
    for path in ("/telegram", "/telegram/chats", "/telegram/posts", "/telegram/broadcasts"):
        assert coach_client.get(path).status_code == 403
    assert coach_client.get("/api/v1/telegram/conversations").status_code == 403
    assert coach_client.get("/admin/telegram").status_code in (403, 404)
    assert set_level(admin_client, seed, "telegram", "read") == 204
    assert coach_client.get("/telegram").status_code == 200
    r = coach_client.post(
        f"/api/v1/telegram/conversations/{world['mine'].id}/messages", json={"text": "x"}
    )
    assert r.status_code == 403  # read only


def test_chats_and_posts_only_where_the_coach_may_post(
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
    db: Session,
    world: dict[str, Any],
) -> None:
    open_chat = TgChat(
        club_id=seed.club.id,
        chat_id="-1001",
        kind="channel",
        title="Відкритий",
        status="active",
        can_post=True,
        post_user_ids=[seed.coach.id],
    )
    closed = TgChat(
        club_id=seed.club.id,
        chat_id="-1002",
        kind="channel",
        title="Закритий",
        status="active",
        can_post=True,
    )
    db.add_all([open_chat, closed])
    db.commit()
    assert [c["title"] for c in coach_client.get("/api/v1/telegram/chats").json()] == ["Відкритий"]
    assert coach_client.get(f"/api/v1/telegram/chats/{closed.id}").status_code == 404
    r = coach_client.post("/api/v1/telegram/posts", json={"chat_id": closed.id, "text": "x"})
    assert r.status_code == 404
    admin_post = admin_client.post(
        "/api/v1/telegram/posts", json={"chat_id": closed.id, "text": "y"}
    ).json()
    assert coach_client.get(f"/api/v1/telegram/posts/{admin_post['id']}").status_code == 404
    assert all(
        p["chat_id"] == open_chat.id for p in coach_client.get("/api/v1/telegram/posts").json()
    )
    # Only admins change chat settings.
    r = coach_client.patch(f"/api/v1/telegram/chats/{open_chat.id}", json={"store_messages": True})
    assert r.status_code == 403
    # The coach edits only own posts.
    mine = coach_client.post(
        "/api/v1/telegram/posts", json={"chat_id": open_chat.id, "text": "моє"}
    ).json()
    other = admin_client.post(
        "/api/v1/telegram/posts", json={"chat_id": open_chat.id, "text": "адмін"}
    ).json()
    assert (
        coach_client.patch(
            f"/api/v1/telegram/posts/{mine['id']}", json={"text": "нове"}
        ).status_code
        == 200
    )
    assert (
        coach_client.patch(
            f"/api/v1/telegram/posts/{other['id']}", json={"text": "нове"}
        ).status_code
        == 403
    )


def test_consent_for_photos_and_results(
    admin_client: TestClient, seed: Seed, db: Session, world: dict[str, Any]
) -> None:
    chat = TgChat(
        club_id=seed.club.id,
        chat_id="-1003",
        kind="channel",
        title="Канал",
        status="active",
        can_post=True,
    )
    db.add(chat)
    yes, no = db.get(Athlete, world["a_mine"]), db.get(Athlete, world["a_other"])
    assert yes is not None and no is not None
    yes.consent_given, no.consent_given = True, False
    yes.photo_key = no.photo_key = f"{seed.club.id}/photos/p.jpg"
    tour = Tournament(club_id=seed.club.id, name="Кубок <міста>", starts_on=date(2026, 5, 1))
    db.add(tour)
    db.flush()
    for a, place in ((yes, 1), (no, 2)):
        db.add(
            Result(
                club_id=seed.club.id,
                athlete_id=a.id,
                tournament_id=tour.id,
                event_name=tour.name,
                event_date=tour.starts_on,
                place=place,
            )
        )
    db.commit()

    r = admin_client.post(
        "/api/v1/telegram/posts", json={"chat_id": chat.id, "athlete_photo": no.id}
    )
    assert r.status_code == 422 and "athlete_photo" in r.text
    r = admin_client.post(
        "/api/v1/telegram/posts", json={"chat_id": chat.id, "athlete_photo": yes.id}
    )
    assert r.status_code == 201 and r.json()["media_kind"] == "photo"
    choices = admin_client.get(f"/telegram/posts/new?chat={chat.id}").text
    assert yes.id in choices and no.id not in choices

    filled = admin_client.post(
        "/api/v1/telegram/templates/results/fill", json={"tournament_id": tour.id}
    ).json()
    assert yes.short_name in filled["text"] and no.short_name not in filled["text"]
    assert filled["excluded"] == 1 and filled["excluded_names"] == [no.short_name]
    assert "Кубок &lt;міста&gt;" in filled["text"]  # names are escaped for Telegram HTML


def test_audit_keeps_counts_and_hashes_only(
    admin_client: TestClient, seed: Seed, db: Session, world: dict[str, Any]
) -> None:
    cid = world["unlinked"].id
    r = admin_client.post(
        f"/api/v1/telegram/conversations/{cid}/link",
        json={"entity_type": "athlete", "entity_id": world["a_mine"]},
    )
    assert r.status_code == 200
    admin_client.delete(f"/api/v1/telegram/conversations/{cid}/link")
    rows = db.scalars(select(AuditLog).where(AuditLog.entity_type.like("tg_%"))).all()
    assert {r.action for r in rows} >= {
        "telegram_conversation_linked",
        "telegram_conversation_unlinked",
    }
    for row in rows:
        blob = f"{row.summary} {row.changes}"
        assert "секретний" not in blob and '"14"' not in blob and "chat=14" not in blob
