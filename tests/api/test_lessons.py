"""Video lessons: the library of the staff, who sees which lesson in the cabinets, the
"watched" marks and adding many at once."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.groups.models import TrainingGroup, TrainingGroupMember
from app.modules.lessons.models import Lesson, LessonView
from tests.api.conftest_b import club, disable_module
from tests.api.test_admin import set_level
from tests.api.test_portal import TODAY, _athlete, _born, _invite, _join
from tests.conftest import Seed

YT = "https://youtu.be/{}?si=tracking"
DRIVE = "https://drive.google.com/file/d/{}/view?usp=sharing"


def _vid(n: int) -> str:
    return f"vid{n:08d}"  # 11 characters, as a YouTube id


def _lesson(
    c: TestClient,
    title: str,
    target: str = "all",
    url: str | None = None,
    expect: int = 201,
    **extra: Any,
) -> Any:
    body = {
        "title": title,
        "url": url or YT.format(_vid(abs(hash(title)) % 10**8)),
        "target": target,
        **extra,
    }
    r = c.post("/api/v1/lessons", json=body)
    assert r.status_code == expect, r.text
    return r.json()


def _mine(c: TestClient, athlete_id: str, expect: int = 200) -> list[str]:
    r = c.get(f"/api/v1/my/athletes/{athlete_id}/lessons")
    assert r.status_code == expect, r.text
    return [x["title"] for x in r.json()] if expect == 200 else []


def test_links_are_checked_and_kept_canonical(admin_client: TestClient, db: Session) -> None:
    yt = _lesson(admin_client, "Захист від проходу", url=YT.format("abcdefghijk"))
    assert (
        yt["url"] == "https://www.youtube.com/watch?v=abcdefghijk" and yt["provider"] == "youtube"
    )
    drive = _lesson(admin_client, "Розминка", url=DRIVE.format("1AbCdEfGhIjKlMnOp"))
    assert drive["url"] == "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOp/view"
    assert drive["provider"] == "drive"
    for bad, key in (
        ("https://vimeo.com/123", "lessons.error.url_host"),
        ("https://youtube.com.evil.example/watch?v=abcdefghijk", "lessons.error.url_host"),
        ("http://www.youtube.com/watch?v=abcdefghijk", "lessons.error.url_https"),
        ("javascript:alert(1)", "lessons.error.url_https"),
    ):
        r = admin_client.post("/api/v1/lessons", json={"title": "x", "url": bad, "target": "all"})
        assert r.status_code == 422 and r.json()["errors"] == {"url": key}, r.text
    # The form says it in words and keeps what was typed.
    page = admin_client.post(
        "/lessons/new", data={"title": "Чужий сайт", "url": "https://vimeo.com/1", "target": "all"}
    )
    assert page.status_code == 422 and "field-error" in page.text and "Чужий сайт" in page.text
    # The library opens the link in a new tab, without the referrer.
    library = admin_client.get("/lessons").text
    assert (
        'href="https://www.youtube.com/watch?v=abcdefghijk" target="_blank" '
        'rel="noopener noreferrer"' in library
    )
    assert db.scalar(select(func.count(Lesson.id))) == 2


def test_coach_reads_with_read_and_manages_only_own_audiences(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    south = club(admin_client, "Південь", [seed.coach.id])
    north = club(admin_client, "Північ")
    everybody = _lesson(admin_client, "Для всіх")
    for_north = _lesson(admin_client, "Для Півночі", f"club:{north}")

    # Without the right: no entry, no page, no API.
    assert 'href="/lessons"' not in coach_client.get("/").text
    assert coach_client.get("/lessons").status_code == 403
    assert coach_client.get("/api/v1/lessons").status_code == 403
    assert coach_client.get("/api/v1/lesson-sections").status_code == 403

    # Read: the library, no way to change it.
    assert set_level(admin_client, seed, "lesson", "read") == 204
    page = coach_client.get("/lessons")
    assert page.status_code == 200 and "Для всіх" in page.text and "/lessons/new" not in page.text
    assert {x["title"] for x in coach_client.get("/api/v1/lessons").json()} == {
        "Для всіх",
        "Для Півночі",
    }
    _lesson(coach_client, "Тренер читає", f"club:{south}", expect=403)
    assert coach_client.get("/lessons/new").status_code == 403
    r = coach_client.patch(f"/api/v1/lessons/{everybody['id']}", json={"title": "x"})
    assert r.status_code == 403
    assert coach_client.post("/api/v1/lesson-sections", json={"name": "Мій"}).status_code == 403

    # Write: the own member clubs; everybody and other clubs stay the administrator's.
    assert set_level(admin_client, seed, "lesson", "write") == 204
    kinds = {a["kind"] for a in coach_client.get("/api/v1/lessons/audiences").json()}
    assert kinds == {"club"}
    own = _lesson(coach_client, "Для Півдня", f"club:{south}")
    _lesson(coach_client, "Тренер усім", "all", expect=422)
    _lesson(coach_client, "Тренер чужим", f"club:{north}", expect=422)
    rows = {x["title"]: x["can_manage"] for x in coach_client.get("/api/v1/lessons").json()}
    assert rows == {"Для всіх": False, "Для Півночі": False, "Для Півдня": True}
    for other in (everybody, for_north):
        assert (
            coach_client.patch(f"/api/v1/lessons/{other['id']}", json={"title": "x"}).status_code
            == 403
        )
        assert coach_client.get(f"/lessons/{other['id']}/edit").status_code == 403
        assert (
            coach_client.post(f"/lessons/{other['id']}/active", data={"active": "0"}).status_code
            == 403
        )
    r = coach_client.patch(
        f"/api/v1/lessons/{own['id']}", json={"title": "Для Півдня, нове", "is_active": False}
    )
    assert r.status_code == 200 and r.json()["is_active"] is False
    r = coach_client.patch(f"/api/v1/lessons/{own['id']}", json={"target": "all"})
    assert r.status_code == 422
    # Deleting is the administrator's: a coach takes a lesson off instead.
    assert coach_client.delete(f"/api/v1/lessons/{own['id']}").status_code == 403
    assert admin_client.delete(f"/api/v1/lessons/{own['id']}").status_code == 204
    assert "Для Півдня" not in str(admin_client.get("/api/v1/lessons?inactive=true").json())


def test_cabinets_see_only_what_is_addressed_to_their_athlete(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь")
    north = club(admin_client, "Північ")
    kid = _athlete(admin_client, "Груповий", _born(10), south)
    sister = _athlete(admin_client, "Сестра", _born(8), north)
    far = _athlete(admin_client, "Далекий", _born(20), north)
    group = TrainingGroup(club_id=seed.club.id, member_club_id=south, name="Діти ранок")
    db.add(group)
    db.flush()
    member = TrainingGroupMember(
        club_id=seed.club.id, group_id=group.id, athlete_id=kid, joined_on=TODAY - timedelta(days=5)
    )
    db.add(member)
    db.commit()
    parent = _join(app, _invite(admin_client, kid, "parent")["url"], "mama")
    # The same parent gets the second child's cabinet too.
    r = admin_client.post(
        f"/api/v1/athletes/{sister}/account/links",
        json={"user_id": _user_id(admin_client, "mama"), "relation": "parent"},
    )
    assert r.status_code in (200, 201, 204), r.text
    stranger = _join(app, _invite(admin_client, far, "self")["url"], "far")

    section = admin_client.post("/api/v1/lesson-sections", json={"name": "Проходи"}).json()
    _lesson(admin_client, "Усім", section_id=section["id"])
    _lesson(admin_client, "Групі", f"group:{group.id}")
    _lesson(admin_client, "Півдню", f"club:{south}")
    _lesson(admin_client, "Півночі", f"club:{north}")
    off = _lesson(admin_client, "Знятий")
    admin_client.patch(f"/api/v1/lessons/{off['id']}", json={"is_active": False})

    assert sorted(_mine(parent, kid)) == ["Групі", "Півдню", "Усім"]
    assert sorted(_mine(parent, sister)) == ["Півночі", "Усім"]
    assert sorted(_mine(stranger, far)) == ["Півночі", "Усім"]
    _mine(stranger, kid, expect=404)  # another family's athlete
    # The page: sections, the switch between the children, the card on /my.
    page = parent.get(f"/my/lessons?a={kid}")
    assert page.status_code == 200 and "data-lesson-switch" in page.text and "Проходи" in page.text
    assert 'rel="noopener noreferrer"' in page.text and "Півночі" not in page.text
    assert "Півночі" in parent.get(f"/my/lessons?a={sister}").text
    assert "Групі" in parent.get(f"/my/lessons?a={kid}&q=груп").text
    assert "Півдню" not in parent.get(f"/my/lessons?a={kid}&q=груп").text
    cabinet = parent.get(f"/my?a={kid}").text
    assert 'data-portal-card="lessons"' in cabinet and 'href="/my/lessons"' in cabinet
    # A section taken off takes its lessons out of the cabinets.
    admin_client.patch(f"/api/v1/lesson-sections/{section['id']}", json={"is_active": False})
    assert "Усім" not in _mine(parent, kid)
    # Leaving the group ends its lessons; the groups module off takes them away too.
    member.left_on = TODAY - timedelta(days=1)
    db.commit()
    assert "Групі" not in _mine(parent, kid)
    member.left_on = None
    db.commit()
    assert "Групі" in _mine(parent, kid)
    disable_module(admin_client, "groups")
    assert "Групі" not in _mine(parent, kid)
    # The staff pages stay closed to the cabinets.
    assert parent.get("/lessons").status_code == 403
    assert parent.get("/api/v1/lessons").status_code == 403
    assert (
        parent.post(
            "/api/v1/lessons", json={"title": "x", "url": YT.format("abcdefghijk"), "target": "all"}
        ).status_code
        == 403
    )


def _user_id(admin: TestClient, username: str) -> str:
    users = admin.get("/api/v1/admin/users").json()
    return str(next(u["id"] for u in users if u["username"] == username))


def test_watched_is_per_account_and_athlete_and_the_staff_sees_a_count(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    kid = _athlete(admin_client, "Глядач", _born(16))
    mother = _join(app, _invite(admin_client, kid, "parent")["url"], "mother")
    himself = _join(app, _invite(admin_client, kid, "self")["url"], "himself")
    other = _athlete(admin_client, "Інший", _born(16))
    stranger = _join(app, _invite(admin_client, other, "self")["url"], "other")
    lesson = _lesson(admin_client, "Перегляд")
    mark = f"/api/v1/my/athletes/{kid}/lessons/{lesson['id']}/watched"

    assert mother.put(mark).status_code == 204
    assert mother.put(mark).status_code == 204  # twice is once
    assert [x["watched"] for x in mother.get(f"/api/v1/my/athletes/{kid}/lessons").json()] == [True]
    assert [x["watched"] for x in himself.get(f"/api/v1/my/athletes/{kid}/lessons").json()] == [
        False
    ]
    assert stranger.put(mark).status_code == 404
    assert stranger.put(f"/api/v1/my/athletes/{other}/lessons/nope/watched").status_code == 404
    # The form of the page does the same.
    r = himself.post(
        f"/my/lessons/{lesson['id']}/watched?a={kid}", data={"watched": "1"}, follow_redirects=False
    )
    assert r.status_code == 303
    assert 'data-lesson-watch="on"' in himself.get(f"/my/lessons?a={kid}").text
    # The staff sees how many athletes watched it, not who: one athlete, two accounts.
    row = admin_client.get("/api/v1/lessons").json()[0]
    assert row["watched"] == 1 and "mother" not in str(row)
    assert db.scalar(select(func.count(LessonView.id))) == 2
    assert 'data-lesson-watched="1"' in admin_client.get("/lessons").text
    assert mother.delete(mark).status_code == 204
    assert [x["watched"] for x in mother.get(f"/api/v1/my/athletes/{kid}/lessons").json()] == [
        False
    ]
    assert admin_client.get("/api/v1/lessons").json()[0]["watched"] == 1  # still himself
    # A lesson taken off cannot be marked.
    admin_client.patch(f"/api/v1/lessons/{lesson['id']}", json={"is_active": False})
    assert mother.put(mark).status_code == 404


def test_many_lessons_at_once_preview_first(admin_client: TestClient, db: Session) -> None:
    admin_client.post("/api/v1/lesson-sections", json={"name": "Розминка"})
    text = "\n".join(
        [
            f"Перший | {YT.format('aaaaaaaaaaa')} | розминка",
            f"Другий | {DRIVE.format('1AbCdEfGhIjKlMn')} | Захисти",
            f"Третій | {YT.format('bbbbbbbbbbb')} | Захисти",
            "Чужий | https://vimeo.com/1 | Захисти",
            "Повтор | https://www.youtube.com/watch?v=aaaaaaaaaaa",
            " | https://youtu.be/ccccccccccc",
            "Лише назва",
            "",
        ]
    )
    r = admin_client.post("/api/v1/lessons/bulk?dry_run=true", json={"text": text, "target": "all"})
    assert r.status_code == 200, r.text
    rows = r.json()["rows"]
    assert r.json()["created"] == 0 and db.scalar(select(func.count(Lesson.id))) == 0
    assert [x["error"] for x in rows] == [
        None,
        None,
        None,
        "lessons.error.url_host",
        "lessons.error.duplicate",
        "lessons.error.title",
        "lessons.error.url_empty",
    ]
    assert [x["new_section"] for x in rows[:3]] == [False, True, False]
    # The page shows the same and creates nothing on "Переглянути".
    page = admin_client.post(
        "/lessons/bulk", data={"text": text, "target": "all", "action": "preview"}
    )
    assert page.status_code == 200 and page.text.count('data-bulk-row="bad"') == 4
    assert "data-bulk-create" in page.text
    assert db.scalar(select(func.count(Lesson.id))) == 0
    created = admin_client.post(
        "/lessons/bulk", data={"text": text, "target": "all", "action": "create"}
    )
    assert created.status_code == 200 and "data-bulk-result" in created.text
    titles = sorted(x["title"] for x in admin_client.get("/api/v1/lessons").json())
    assert titles == ["Другий", "Перший", "Третій"]
    sections = [s["name"] for s in admin_client.get("/api/v1/lesson-sections").json()]
    assert sections == ["Розминка", "Захисти"]
    # Again: everything is a duplicate now.
    again = admin_client.post("/api/v1/lessons/bulk", json={"text": text, "target": "all"}).json()
    assert again["created"] == 0
    r = admin_client.post("/api/v1/lessons/bulk", json={"text": "", "target": "all"})
    assert r.status_code == 422 and "text" in r.json()["errors"]
    r = admin_client.post("/api/v1/lessons/bulk", json={"text": "x | y", "target": "club:nope"})
    assert r.status_code == 422 and "target" in r.json()["errors"]


def test_module_off_for_the_cabinets_or_the_club(app: FastAPI, admin_client: TestClient) -> None:
    kid = _athlete(admin_client, "Вимкнений", _born(20))
    c = _join(app, _invite(admin_client, kid, "self")["url"], "off")
    _lesson(admin_client, "Урок")
    assert 'href="/my/lessons"' in c.get("/my").text
    disable_module(admin_client, "lessons", "athlete")
    page = c.get("/my")
    assert 'href="/my/lessons"' not in page.text and 'data-portal-card="lessons"' not in page.text
    assert c.get("/my/lessons").status_code == 404
    assert c.get(f"/api/v1/my/athletes/{kid}/lessons").status_code == 404
    assert admin_client.get("/lessons").status_code == 200
    disable_module(admin_client, "lessons")
    assert admin_client.get("/lessons").status_code == 404
    assert admin_client.get("/api/v1/lessons").status_code == 404


def test_closed_cabinets_and_an_ended_link(app: FastAPI, admin_client: TestClient) -> None:
    kid = _athlete(admin_client, "Закритий", _born(20))
    c = _join(app, _invite(admin_client, kid, "self")["url"], "closed")
    _lesson(admin_client, "Урок")
    assert _mine(c, kid) == ["Урок"]
    disable_module(admin_client, "portal")
    assert c.get(f"/api/v1/my/athletes/{kid}/lessons").status_code == 404
    assert admin_client.get("/lessons").status_code == 200


def test_sections_are_managed_on_the_page(admin_client: TestClient, db: Session) -> None:
    r = admin_client.post("/lessons/sections", data={"name": "Захисти"}, follow_redirects=False)
    assert r.status_code == 303
    section = admin_client.get("/api/v1/lesson-sections").json()[0]
    assert admin_client.post("/api/v1/lesson-sections", json={"name": "захисти"}).status_code == 422
    r = admin_client.post(
        f"/lessons/sections/{section['id']}", data={"name": "Захист"}, follow_redirects=False
    )
    assert r.status_code == 303
    lesson = _lesson(admin_client, "У розділі", section_id=section["id"])
    assert admin_client.delete(f"/api/v1/lesson-sections/{section['id']}").status_code == 204
    assert admin_client.get(f"/api/v1/lessons/{lesson['id']}").json()["section_id"] is None
    page = admin_client.get("/lessons").text
    assert "data-lesson-sections" in page and "У розділі" in page
