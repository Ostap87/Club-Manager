"""Messages between the club and the personal cabinets; announcements."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.models import AuditLog
from app.core.prefs import set_pref
from app.modules.groups.models import TrainingGroup, TrainingGroupMember
from app.modules.messages import service as message_service
from app.modules.messages.models import CabinetAnnouncement, CabinetMessage
from app.modules.messages.service import SEEN_PREF
from app.modules.notifications.delivery import MESSAGE_WINDOW_MINUTES, on_cabinet_message
from app.modules.notifications.models import Delivery
from tests.api.conftest_b import club, disable_module, menu_with_tabs
from tests.api.test_admin import set_level
from tests.api.test_portal import TODAY, _athlete, _born, _invite, _join
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed, clock_was_ahead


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
    assert "1 непрочитане" in admin_client.get("/messages").text  # spoken in the right form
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
    assert 'href="/messages"' not in menu_with_tabs(coach_client)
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


def test_messages_around_the_edge_of_a_window_make_one_notice(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    child = _athlete(admin_client, "Межовий", _born(20))
    cabinet = _join(app, _invite(admin_client, child, "self")["url"], "mezha")
    _say(cabinet, child, "Перше")
    link = f"/messages/{child}"
    notice = db.scalars(select(Delivery).where(Delivery.link == link)).one()

    # An edge between two windows of the dedup key, away from the notice's own window.
    window = MESSAGE_WINDOW_MINUTES * 60
    edge = datetime.fromtimestamp((utcnow().timestamp() // window + 2) * window, UTC)
    notice.created_at = edge - timedelta(seconds=5)

    def written(when: datetime) -> str:
        message = CabinetMessage(
            club_id=seed.club.id,
            athlete_id=child,
            author_name="Межовий",
            from_staff=False,
            body="Ще одне",
            created_at=when,
        )
        db.add(message)
        db.commit()
        return message.id

    # Ten seconds later, but in the next window: the person has just been told.
    assert on_cabinet_message(db, seed.club.id, written(edge + timedelta(seconds=5))) == 0
    # A whole window after the notice: a new one.
    late = edge + timedelta(seconds=window + 5)
    assert on_cabinet_message(db, seed.club.id, written(late)) == 1
    assert len(db.scalars(select(Delivery).where(Delivery.link == link)).all()) == 2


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
    assert _count(cabinet, "/my/messages") == 0 and "/my/messages?a=" not in cabinet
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
    assert r.status_code == 404  # not the coach's to see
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
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    aid = _athlete(admin_client, "Балакучий", _born(20))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "talker")
    for n in range(30):
        _say(c, aid, f"Повідомлення {n}")
    _say(c, aid, "Ще одне", expect=422)
    assert admin_client.get("/api/v1/messages/threads").json()[0]["unread"] == 30
    _answer(admin_client, aid, "Досить")  # the staff is not limited
    with monkeypatch.context() as m:
        clock_was_ahead(m, message_service)
        _say(c, aid, "Годинник виправлено")

    disable_module(admin_client, "messages", "athlete")
    assert c.get("/my/messages").status_code == 404
    page = c.get("/my")
    assert page.status_code == 200 and 'href="/my/messages"' not in page.text
    assert "/my/messages?a=" not in page.text
    assert admin_client.get("/messages").status_code == 200
    disable_module(admin_client, "messages")
    assert admin_client.get("/messages").status_code == 404
    assert "data-message-section" not in admin_client.get(f"/athletes/{aid}?tab=contact").text


def test_messages_hidden_from_a_coach_are_closed_to_that_coach(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь", [seed.coach.id])
    aid = _athlete(admin_client, "Прихований", _born(20), south)
    c = _join(app, _invite(admin_client, aid, "self")["url"], "hidden")
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    assert set_level(admin_client, seed, "message", "write") == 204
    ui_set(admin_client, "nav:/messages", False, seed.coach.id)

    _say(c, aid, "Таємне питання")
    assert coach_client.get("/messages").status_code == 404
    assert coach_client.get(f"/api/v1/messages/threads/{aid}").status_code == 404
    profile = coach_client.get(f"/athletes/{aid}?tab=contact")
    assert profile.status_code == 200
    assert "data-message-section" not in profile.text and "Таємне питання" not in profile.text
    db.expire_all()
    told = db.scalars(select(Delivery).where(Delivery.kind == "cabinet_message")).all()
    assert {d.recipient_user_id for d in told} == {seed.admin.id}

    # A club-wide default for the staff's entry does not close the cabinets.
    ui_set(admin_client, "nav:/messages", False)
    assert c.get("/my/messages").status_code == 200
    assert 'href="/my/messages"' in c.get("/my").text
    _say(c, aid, "Кабінет працює")
    ui_set(admin_client, "nav:/club", False)
    assert c.get("/club").status_code == 200  # the settings arrange the staff's menu


def test_an_old_announcement_is_not_pushed_out_by_other_audiences(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь")
    north = club(admin_client, "Північ")
    aid = _athlete(admin_client, "Тихий", _born(20), north)
    c = _join(app, _invite(admin_client, aid, "self")["url"], "quiet")
    old = _announce(admin_client, f"club:{north}", "Старе для Півночі")
    db.add_all(
        CabinetAnnouncement(
            club_id=seed.club.id,
            title=f"Південь {n}",
            body="x",
            audience="club",
            audience_id=south,
            author_name="A",
        )
        for n in range(230)
    )
    db.commit()
    cabinet = c.get("/my").text
    assert _count(cabinet, "/my/messages") == 1 and "/my/messages?a=" in cabinet
    seen = c.get(f"/api/v1/my/athletes/{aid}/announcements").json()
    assert [n["title"] for n in seen] == ["Старе для Півночі"]
    assert _count(c.get("/my").text, "/my/messages") == 0  # reading them reads them
    # ...and the administrator can still take it down.
    r = admin_client.post(f"/api/v1/messages/announcements/{old['id']}/close")
    assert r.status_code == 200
    assert c.get(f"/api/v1/my/athletes/{aid}/announcements").json() == []


def test_a_group_announcement_reaches_the_group_whatever_the_cabinets_show(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь")
    aid = _athlete(admin_client, "Учасник", _born(20), south)
    group = TrainingGroup(club_id=seed.club.id, member_club_id=south, name="Ранкова")
    db.add(group)
    db.flush()
    db.add(
        TrainingGroupMember(
            club_id=seed.club.id, group_id=group.id, athlete_id=aid, joined_on=TODAY
        )
    )
    db.commit()
    c = _join(app, _invite(admin_client, aid, "self")["url"], "member")
    disable_module(admin_client, "groups", "athlete")  # no schedule card in the cabinets
    assert 'data-portal-card="groups"' not in c.get("/my/training").text
    _announce(admin_client, f"group:{group.id}", "Групі попри все")
    seen = c.get(f"/api/v1/my/athletes/{aid}/announcements").json()
    assert [n["title"] for n in seen] == ["Групі попри все"]


def test_no_messages_from_closed_cabinets(app: FastAPI, admin_client: TestClient) -> None:
    aid = _athlete(admin_client, "Зачинений", _born(20))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "shut")
    _say(c, aid, "Поки відчинено")
    disable_module(admin_client, "portal")
    assert c.get("/my/messages").status_code == 404
    assert c.get(f"/api/v1/my/athletes/{aid}/messages").status_code == 404
    assert c.get(f"/api/v1/my/athletes/{aid}/announcements").status_code == 404
    _say(c, aid, "Крізь зачинені двері", expect=404)
    r = c.post(f"/my/messages?a={aid}", data={"body": "Крізь зачинені двері"})
    assert r.status_code == 404
    # The staff keeps the thread and is told that nobody will read an answer.
    page = admin_client.get(f"/messages/{aid}")
    assert page.status_code == 200 and "Поки відчинено" in page.text
    assert "data-message-nobody" in page.text


def test_unread_counts_follow_what_each_person_opened(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    south = club(admin_client, "Південь", [seed.coach.id])
    one = _athlete(admin_client, "Перший", _born(20), south)
    two = _athlete(admin_client, "Другий", _born(20), south)
    a = _join(app, _invite(admin_client, one, "self")["url"], "one")
    b = _join(app, _invite(admin_client, two, "self")["url"], "two")
    assert set_level(admin_client, seed, "message", "read") == 204
    for text in ("раз", "два", "три"):
        _say(a, one, text)
    _say(b, two, "раз")

    def unread(c: TestClient) -> dict[str, int]:
        return {t["athlete_id"]: t["unread"] for t in c.get("/api/v1/messages/threads").json()}

    assert unread(admin_client) == {one: 3, two: 1} == unread(coach_client)
    assert _count(coach_client.get("/").text, "/messages") == 4
    # The coach opens one thread: only the coach's count changes.
    assert coach_client.get(f"/messages/{one}").status_code == 200
    assert unread(coach_client) == {one: 0, two: 1} and unread(admin_client) == {one: 3, two: 1}
    _say(a, one, "чотири")
    assert unread(coach_client) == {one: 1, two: 1} and unread(admin_client) == {one: 4, two: 1}
    # Deleting a message takes it out of the counts.
    last = admin_client.get(f"/api/v1/messages/threads/{two}").json()[-1]
    assert admin_client.delete(f"/api/v1/messages/{last['id']}").status_code == 204
    assert unread(coach_client) == {one: 1}
    # A wrong thread in the address of a delete is refused.
    first = admin_client.get(f"/api/v1/messages/threads/{one}").json()[0]
    r = admin_client.post(f"/messages/{two}/{first['id']}/delete")
    assert r.status_code == 404
    # The thread was opened while the clock was ahead: what comes later is not "seen".
    prefs = dict.fromkeys((f"t:{one}", f"n:{one}"), (utcnow() + timedelta(days=30)).isoformat())
    set_pref(db, seed.coach.id, seed.club.id, SEEN_PREF, prefs, mark=True)
    db.commit()
    _say(a, one, "п'ять")
    assert unread(coach_client)[one] >= 1
