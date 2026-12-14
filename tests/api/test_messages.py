"""Messages between the club and the personal cabinets; announcements."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import AuditLog
from app.modules.groups.models import TrainingGroup, TrainingGroupMember
from app.modules.messages.models import CabinetAnnouncement, CabinetMessage
from app.modules.notifications.models import Delivery
from tests.api.conftest_b import club, disable_module
from tests.api.test_admin import set_level
from tests.api.test_portal import TODAY, _athlete, _born, _invite, _join
from tests.conftest import Seed


def _say(c: TestClient, athlete_id: str, text: str, expect: int = 201) -> Any:
    r = c.post(f"/api/v1/my/athletes/{athlete_id}/messages", json={"body": text})
    assert r.status_code == expect, r.text
    return r.json()


def _answer(c: TestClient, athlete_id: str, text: str, expect: int = 201) -> Any:
    r = c.post(f"/api/v1/messages/threads/{athlete_id}", json={"body": text})
    assert r.status_code == expect, r.text
    return r.json()


def _announce(c: TestClient, target: str, title: str, expect: int = 201) -> Any:
    body = {"title": title, "body": f"Текст: {title}", "target": target}
    r = c.post("/api/v1/messages/announcements", json=body)
    assert r.status_code == expect, r.text
    return r.json()


def _count(page: str, href: str) -> int:
    """The number next to a menu entry (0: none)."""
    found = re.search(rf'href="{re.escape(href)}"[^>]*>.*?</a>', page, re.S)
    assert found is not None, href
    number = re.search(r'class="nav-count"[^>]*>(\d+)<', found.group(0))
    return int(number.group(1)) if number else 0


def test_a_parent_writes_and_the_club_answers(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    child = _athlete(admin_client, "Малюк", _born(10))
    other = _athlete(admin_client, "Сторонній", _born(10))
    parent = _join(app, _invite(admin_client, child, "parent")["url"], "mama", "Олена Мама")
    stranger = _join(app, _invite(admin_client, other, "parent")["url"], "tato", "Чужий Тато")

    # The cabinet has the page and the menu entry; nothing is unread yet.
    page = parent.get("/my/messages")
    assert page.status_code == 200 and "data-message-form" in page.text
    assert _count(parent.get("/my").text, "/my/messages") == 0

    sent = _say(parent, child, "  Добрий день!\r\nЧи буде тренування?  ")
    assert sent["body"] == "Добрий день!\nЧи буде тренування?" and sent["from_staff"] is False
    assert sent["author_name"] == "Олена Мама"
    # The staff sees the thread with one unread message, in the menu too.
    threads = admin_client.get("/api/v1/messages/threads").json()
    assert [(t["athlete_id"], t["unread"]) for t in threads] == [(child, 1)]
    home = admin_client.get("/").text
    assert _count(home, "/messages") == 1
    opened = admin_client.get(f"/messages/{child}")
    assert opened.status_code == 200 and "Чи буде тренування?" in opened.text
    assert "Олена Мама" in opened.text and "data-message-holders" in opened.text
    assert _count(admin_client.get("/").text, "/messages") == 0  # opening reads it

    answer = _answer(admin_client, child, "Так, о 17:00.")
    assert answer["from_staff"] is True
    assert _count(parent.get("/my").text, "/my/messages") == 1
    shown = parent.get(f"/my/messages?a={child}").text
    assert "Так, о 17:00." in shown and shown.count("data-message=") == 2
    assert _count(parent.get("/my").text, "/my/messages") == 0
    thread = parent.get(f"/api/v1/my/athletes/{child}/messages").json()
    assert [m["from_staff"] for m in thread] == [False, True]

    # Another family reads and writes nothing here.
    assert stranger.get(f"/api/v1/my/athletes/{child}/messages").status_code == 404
    _say(stranger, child, "Чужий лист", expect=404)
    r = stranger.post(f"/my/messages?a={child}", data={"body": "Чужий лист"})
    assert r.status_code == 404
    assert "Чи буде тренування?" not in stranger.get(f"/my/messages?a={child}").text
    # ...and the pages of the staff stay closed to the cabinets.
    assert parent.get("/messages").status_code == 403
    assert parent.get(f"/api/v1/messages/threads/{child}").status_code == 403
    _answer(parent, child, "Я не тренер", expect=403)

    # What is written is checked.
    _say(parent, child, "   ", expect=422)
    _say(parent, child, "я" * 2001, expect=422)
    bad = parent.post(f"/my/messages?a={child}", data={"body": ""})
    assert bad.status_code == 422 and "field-error" in bad.text
    # The trail keeps who wrote and when, not the text.
    rows = db.scalars(select(AuditLog).where(AuditLog.entity_type == "cabinet_message")).all()
    assert rows and all("тренування" not in str(a.changes) for a in rows)

    # An administrator takes a message out; a coach or a cabinet cannot.
    assert parent.delete(f"/api/v1/messages/{sent['id']}").status_code == 403
    assert admin_client.delete(f"/api/v1/messages/{sent['id']}").status_code == 204
    assert "Чи буде тренування?" not in parent.get(f"/my/messages?a={child}").text
    kept = db.get(CabinetMessage, sent["id"])
    assert kept is not None and kept.deleted_at is not None


def test_coach_reads_and_writes_only_with_the_right_and_the_own_athletes(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь", [seed.coach.id])
    north = club(admin_client, "Північ")
    mine = _athlete(admin_client, "Свій", _born(20), south)
    foreign = _athlete(admin_client, "Чужий", _born(20), north)
    a = _join(app, _invite(admin_client, mine, "self")["url"], "sviy")
    b = _join(app, _invite(admin_client, foreign, "self")["url"], "chuzhyi")
    _say(a, mine, "Питання від свого")
    _say(b, foreign, "Питання від чужого")
    assert set_level(admin_client, seed, "athlete.core", "read") == 204

    # Without the right: no entry, no pages, no section on the profile.
    assert 'href="/messages"' not in coach_client.get("/").text
    assert coach_client.get("/messages").status_code == 403
    assert coach_client.get("/api/v1/messages/threads").status_code == 403
    assert "data-message-section" not in coach_client.get(f"/athletes/{mine}?tab=contact").text

    # Read: the threads of the own athletes; no way to answer.
    assert set_level(admin_client, seed, "message", "read") == 204
    threads = coach_client.get("/api/v1/messages/threads").json()
    assert [t["athlete_id"] for t in threads] == [mine]
    page = coach_client.get(f"/messages/{mine}")
    assert page.status_code == 200 and "data-message-form" not in page.text
    assert "Питання від чужого" not in coach_client.get("/messages").text
    assert coach_client.get(f"/messages/{foreign}").status_code == 404
    assert coach_client.get(f"/api/v1/messages/threads/{foreign}").status_code == 404
    _answer(coach_client, mine, "Не можу", expect=403)
    assert "data-message-section" in coach_client.get(f"/athletes/{mine}?tab=contact").text
    found = coach_client.get("/messages?q=Чуж").text
    assert "data-message-found" in found and f"/messages/{foreign}" not in found
    assert f"/messages/{mine}" in coach_client.get("/messages?q=Свій").text

    # Write: answers the own athletes only.
    assert set_level(admin_client, seed, "message", "write") == 204
    assert _answer(coach_client, mine, "Відповідь тренера")["author_name"] == "Coach"
    _answer(coach_client, foreign, "Чужому", expect=404)
    r = coach_client.post(f"/messages/{mine}", data={"body": "Ще одна"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/messages/{mine}"
    assert "Відповідь тренера" in a.get("/my/messages").text
    # Only an administrator removes messages.
    message = db.scalar(select(CabinetMessage).where(CabinetMessage.body == "Ще одна"))
    assert message is not None
    assert coach_client.delete(f"/api/v1/messages/{message.id}").status_code == 403
    r = coach_client.post(f"/messages/{mine}/{message.id}/delete")
    assert r.status_code == 403

    # The staff who may read the thread hear of a message from the cabinet, once for
    # several messages in a row; nobody hears of the club's own answers.
    db.expire_all()
    told = db.scalars(select(Delivery).where(Delivery.kind == "cabinet_message")).all()
    by_thread: dict[str, set[str | None]] = {}
    for d in told:
        by_thread.setdefault(d.link or "", set()).add(d.recipient_user_id)
        assert "Питання" not in d.title + d.body  # the text stays in the application
    assert by_thread == {
        f"/messages/{mine}": {seed.admin.id},  # the coach had no right yet
        f"/messages/{foreign}": {seed.admin.id},
    }
    _say(a, mine, "Друге питання")
    _say(a, mine, "Третє питання")
    db.expire_all()
    told = db.scalars(select(Delivery).where(Delivery.kind == "cabinet_message")).all()
    mine_told = sorted(str(d.recipient_user_id) for d in told if d.link == f"/messages/{mine}")
    assert mine_told == sorted([seed.admin.id, seed.coach.id])


def test_announcements_reach_those_they_are_for(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь", [seed.coach.id])
    north = club(admin_client, "Північ")
    kid = _athlete(admin_client, "Груповий", _born(20), south)
    mate = _athlete(admin_client, "Клубний", _born(20), south)
    far = _athlete(admin_client, "Далекий", _born(20), north)
    group = TrainingGroup(club_id=seed.club.id, member_club_id=south, name="Дорослі вечір")
    db.add(group)
    db.flush()
    db.add(
        TrainingGroupMember(
            club_id=seed.club.id,
            group_id=group.id,
            athlete_id=kid,
            joined_on=TODAY - timedelta(days=5),
        )
    )
    db.commit()
    in_group = _join(app, _invite(admin_client, kid, "self")["url"], "grp")
    in_club = _join(app, _invite(admin_client, mate, "self")["url"], "clb")
    elsewhere = _join(app, _invite(admin_client, far, "self")["url"], "far")

    kinds = {a["kind"] for a in admin_client.get("/api/v1/messages/audiences").json()}
    assert kinds == {"all", "club", "group"}
    everybody = _announce(admin_client, "all", "Для всіх")
    for_group = _announce(admin_client, f"group:{group.id}", "Для групи")
    for_club = _announce(admin_client, f"club:{south}", "Для клубу Південь")
    _announce(admin_client, "group:nope", "Нікому", expect=422)
    _announce(admin_client, "", "Нікому", expect=422)
    r = admin_client.post(
        "/api/v1/messages/announcements", json={"title": "", "body": "", "target": "all"}
    )
    assert r.status_code == 422 and set(r.json()["errors"]) == {"title", "body"}

    def titles(c: TestClient, athlete_id: str) -> list[str]:
        r = c.get(f"/api/v1/my/athletes/{athlete_id}/announcements")
        assert r.status_code == 200, r.text
        return [n["title"] for n in r.json()]

    assert titles(in_group, kid) == ["Для клубу Південь", "Для групи", "Для всіх"]
    assert titles(in_club, mate) == ["Для клубу Південь", "Для всіх"]
    assert titles(elsewhere, far) == ["Для всіх"]
    # The cabinet shows them as a card and counts the unread ones in the menu.
    assert elsewhere.get(f"/api/v1/my/athletes/{kid}/announcements").status_code == 404
    cabinet = in_club.get("/my").text
    assert 'data-portal-card="messages"' in cabinet and "Для клубу Південь" in cabinet
    assert "Для групи" not in cabinet
    _announce(admin_client, "all", "Свіже")
    assert _count(in_club.get("/my").text, "/my/messages") == 1
    assert "Свіже" in in_club.get("/my/messages").text
    assert _count(in_club.get("/my").text, "/my/messages") == 0

    # A coach announces to the own member clubs and groups, never to everybody, and
    # does not see what is addressed elsewhere.
    assert set_level(admin_client, seed, "message", "write") == 204
    assert set_level(admin_client, seed, "training.group", "read") == 204
    offered = coach_client.get("/api/v1/messages/audiences").json()
    assert {a["kind"] for a in offered} == {"club", "group"}
    _announce(coach_client, "all", "Тренер усім", expect=422)
    _announce(coach_client, f"club:{north}", "Тренер чужим", expect=422)
    own = _announce(coach_client, f"group:{group.id}", "Тренер групі")
    north_news = _announce(admin_client, f"club:{north}", "Лише Північ")
    seen = [n["title"] for n in coach_client.get("/api/v1/messages/announcements").json()]
    assert "Лише Північ" not in seen and {"Тренер групі", "Для всіх", "Для групи"} <= set(seen)
    page = coach_client.get("/messages/announcements")
    assert page.status_code == 200 and "data-news-form" in page.text
    r = coach_client.post(
        "/messages/announcements",
        data={"title": "Із форми", "body": "Текст", "target": f"club:{south}"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    bad = coach_client.post("/messages/announcements", data={"title": "Без адресата", "body": "x"})
    assert bad.status_code == 422 and "field-error" in bad.text

    # Taking down: the coach the own kind, the administrator anything; deleting is the
    # administrator's.
    r = coach_client.post(f"/api/v1/messages/announcements/{everybody['id']}/close")
    assert r.status_code == 403
    r = coach_client.post(f"/api/v1/messages/announcements/{north_news['id']}/close")
    assert r.status_code == 403
    r = coach_client.post(f"/api/v1/messages/announcements/{own['id']}/close")
    assert r.status_code == 200 and r.json()["is_active"] is False
    assert "Тренер групі" not in titles(in_group, kid)
    assert (
        coach_client.delete(f"/api/v1/messages/announcements/{for_club['id']}").status_code == 403
    )
    assert (
        admin_client.delete(f"/api/v1/messages/announcements/{for_club['id']}").status_code == 204
    )
    assert "Для клубу Південь" not in titles(in_club, mate)
    row = db.get(CabinetAnnouncement, for_club["id"])
    assert row is not None and row.deleted_at is not None
    closed = admin_client.get("/api/v1/messages/announcements", params={"closed": "true"}).json()
    assert "Тренер групі" in [n["title"] for n in closed]

    # Leaving the group ends its announcements for the athlete; the groups module
    # switched off takes the group audience away.
    member = db.scalar(select(TrainingGroupMember).where(TrainingGroupMember.athlete_id == kid))
    assert member is not None
    member.left_on = TODAY - timedelta(days=1)
    db.commit()
    assert "Для групи" not in titles(in_group, kid)
    member.left_on = None
    db.commit()
    assert for_group["title"] in titles(in_group, kid)
    disable_module(admin_client, "groups")
    assert "Для групи" not in titles(in_group, kid)
    assert {a["kind"] for a in admin_client.get("/api/v1/messages/audiences").json()} == {
        "all",
        "club",
    }
    assert admin_client.get("/messages/announcements").status_code == 200


def test_a_cabinet_cannot_flood_and_the_module_can_be_off(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    aid = _athlete(admin_client, "Балакучий", _born(20))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "talker")
    for n in range(30):
        _say(c, aid, f"Повідомлення {n}")
    _say(c, aid, "Ще одне", expect=422)
    assert admin_client.get("/api/v1/messages/threads").json()[0]["unread"] == 30
    _answer(admin_client, aid, "Досить")  # the staff is not limited

    disable_module(admin_client, "messages", "athlete")
    assert c.get("/my/messages").status_code == 404
    page = c.get("/my")
    assert page.status_code == 200 and 'href="/my/messages"' not in page.text
    assert 'data-portal-card="messages"' not in page.text
    assert admin_client.get("/messages").status_code == 200
    disable_module(admin_client, "messages")
    assert admin_client.get("/messages").status_code == 404
    assert "data-message-section" not in admin_client.get(f"/athletes/{aid}?tab=contact").text
