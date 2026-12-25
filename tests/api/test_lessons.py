"""Video lessons: the library of the staff, who sees which lesson in the cabinets, the
"watched" marks and adding many at once."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from markupsafe import escape
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from app.core.db import get_db, utcnow
from app.core.models import Club
from app.modules.athletes.models import MemberClub
from app.modules.groups.models import TrainingGroup, TrainingGroupMember
from app.modules.lessons.links import parse_link
from app.modules.lessons.models import Lesson, LessonSection, LessonView
from tests.api.conftest_b import club, disable_module, discipline
from tests.api.test_admin import set_level
from tests.api.test_portal import TODAY, _athlete, _born, _invite, _join
from tests.conftest import Seed

YT = "https://youtu.be/{}?si=tracking"
DRIVE = "https://drive.google.com/file/d/{}/view?usp=sharing"
TRASH = "/api/v1/admin/trash"
BULK = "/api/v1/lessons/bulk"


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


def _kinds(c: TestClient) -> set[str]:
    """The kinds of audience the client may address a lesson to."""
    return {a["kind"] for a in c.get("/api/v1/lessons/audiences").json()}


def _can_manage(c: TestClient) -> dict[str, bool]:
    return {x["title"]: x["can_manage"] for x in c.get("/api/v1/lessons?inactive=true").json()}


def _statements(c: TestClient, path: str) -> int:
    """How many statements the database gets for one request."""
    seen: list[str] = []

    def note(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        seen.append(statement)

    engine = get_db().engine
    event.listen(engine, "before_cursor_execute", note)
    try:
        assert c.get(path).status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", note)
    return len(seen)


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
    # A search that found nothing offers to drop it (audit ST-5).
    none = admin_client.get("/lessons?q=немаєтакого&show=all").text
    assert '<a class="btn btn-secondary mt-2" href="/lessons?show=all" data-filter-reset>' in none
    assert "btn-secondary mt-2" not in library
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
    assert f'href="/my/lessons?a={kid}" data-portal-brief' in cabinet  # a line of the first page
    assert 'href="/my/lessons"' in cabinet  # and the menu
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
    assert 'href="/my/lessons"' not in page.text and "/my/lessons?a=" not in page.text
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


# ---- sections are shared: a coach changes one only while its lessons are the coach's ----


def test_coach_changes_a_section_only_while_every_lesson_in_it_is_the_coach_s(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    south = club(admin_client, "Південь", [seed.coach.id])
    north = club(admin_client, "Північ")
    shared = admin_client.post("/api/v1/lesson-sections", json={"name": "Спільний"}).json()
    assert shared["can_manage"] is True
    _lesson(admin_client, "Для всіх", section_id=shared["id"])
    _lesson(admin_client, "Для Півночі", f"club:{north}", section_id=shared["id"])
    assert set_level(admin_client, seed, "lesson", "write") == 204

    # Somebody else's lessons are in it: the coach cannot take them all off at once by
    # taking off the section, nor rename or move it. Through the API and the page.
    api = f"/api/v1/lesson-sections/{shared['id']}"
    for body in ({"is_active": False}, {"name": "Чуже"}, {"sort_order": 1}):
        assert coach_client.patch(api, json=body).status_code == 403, body
    for data in ({"active": "0"}, {"name": "Чуже", "sort_order": "1"}):
        r = coach_client.post(f"/lessons/sections/{shared['id']}", data=data)
        assert r.status_code == 403, data
    # The coach's own lesson in it does not make the section the coach's.
    _lesson(coach_client, "Мій у спільному", f"club:{south}", section_id=shared["id"])
    assert coach_client.patch(api, json={"is_active": False}).status_code == 403
    assert admin_client.get("/api/v1/lesson-sections").json() == [shared]  # nothing changed
    assert coach_client.get("/api/v1/lesson-sections").json() == [{**shared, "can_manage": False}]
    page = coach_client.get("/lessons").text
    assert "data-sections-shared" in page and "data-section-edit" not in page
    assert f'action="/lessons/sections/{shared["id"]}"' not in page

    # A section the coach made, empty or with the coach's lessons only, is the coach's.
    r = coach_client.post("/api/v1/lesson-sections", json={"name": "Мій"})
    assert r.status_code == 201 and r.json()["can_manage"] is True
    own = r.json()["id"]
    assert coach_client.patch(f"/api/v1/lesson-sections/{own}", json={"name": "Мої"}).json() == {
        **r.json(),
        "name": "Мої",
    }
    _lesson(coach_client, "Мій урок", f"club:{south}", section_id=own)
    assert f'action="/lessons/sections/{own}"' in coach_client.get("/lessons").text
    r = coach_client.post(f"/lessons/sections/{own}", data={"active": "0"}, follow_redirects=False)
    assert r.status_code == 303
    r = coach_client.patch(f"/api/v1/lesson-sections/{own}", json={"is_active": True})
    assert r.status_code == 200 and r.json()["is_active"] is True
    # The administrator puts a lesson for everybody into it: now it is shared too.
    _lesson(admin_client, "Усім, у розділі тренера", section_id=own)
    r = coach_client.patch(f"/api/v1/lesson-sections/{own}", json={"is_active": False})
    assert r.status_code == 403
    r = admin_client.patch(f"/api/v1/lesson-sections/{own}", json={"is_active": False})
    assert r.status_code == 200 and r.json()["is_active"] is False


# ---- the group audience as a coach -------------------------------------------------------


def test_coach_addresses_and_manages_lessons_of_own_groups_only(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь", [seed.coach.id])
    north = club(admin_client, "Північ")
    own = TrainingGroup(club_id=seed.club.id, member_club_id=south, name="Діти Півдня")
    other = TrainingGroup(club_id=seed.club.id, member_club_id=north, name="Діти Півночі")
    db.add_all([own, other])
    db.commit()
    foreign = _lesson(admin_client, "Чужій групі", f"group:{other.id}")
    assert set_level(admin_client, seed, "lesson", "write") == 204

    # Without the right to see the groups a coach addresses member clubs only.
    assert _kinds(coach_client) == {"club"}
    _lesson(coach_client, "Групі без права", f"group:{own.id}", expect=422)
    assert set_level(admin_client, seed, "training.group", "read") == 204
    audiences = coach_client.get("/api/v1/lessons/audiences").json()
    groups = [o for a in audiences if a["kind"] == "group" for o in a["options"]]
    assert groups == [{"target": f"group:{own.id}", "name": "Діти Півдня"}]

    mine = _lesson(coach_client, "Своїй групі", f"group:{own.id}")
    _lesson(coach_client, "Чужій від тренера", f"group:{other.id}", expect=422)
    assert _can_manage(coach_client) == {"Чужій групі": False, "Своїй групі": True}
    url = f"/api/v1/lessons/{mine['id']}"
    r = coach_client.patch(f"/api/v1/lessons/{foreign['id']}", json={"title": "x"})
    assert r.status_code == 403
    r = coach_client.patch(url, json={"target": f"group:{other.id}"})
    assert r.status_code == 422 and r.json()["errors"] == {"target": "lessons.error.target"}
    # The coach's group is named; another club's group is "a group" and no more.
    page = coach_client.get("/lessons").text
    assert "Група: Діти Півдня" in page and "Діти Півночі" not in page
    assert "Група: Діти Півночі" in admin_client.get("/lessons").text

    # A group that is switched off is not offered for a new lesson, but its lessons still
    # reach the cabinets, so they stay the coach's to change and to take off.
    own.is_active = False
    db.commit()
    assert _kinds(coach_client) == {"club"}
    _lesson(coach_client, "Вимкненій групі", f"group:{own.id}", expect=422)
    r = coach_client.patch(url, json={"title": "Своїй групі, нове", "is_active": False})
    assert r.status_code == 200 and r.json()["is_active"] is False
    own.is_active = True
    db.commit()

    # Groups off for the coach's role: no group audience and no group names for the coach.
    disable_module(admin_client, "groups", "coach")
    assert _kinds(coach_client) == {"club"}
    assert _can_manage(coach_client) == {"Чужій групі": False, "Своїй групі, нове": False}
    assert coach_client.patch(url, json={"title": "x"}).status_code == 403
    _lesson(coach_client, "Групі без модуля", f"group:{own.id}", expect=422)
    assert "Діти Півдня" not in coach_client.get("/lessons?show=all").text


def test_names_of_clubs_and_groups_are_for_those_who_work_with_them(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь", [seed.coach.id])
    north = club(admin_client, "Північ")
    group = TrainingGroup(club_id=seed.club.id, member_club_id=north, name="Ранкова")
    db.add(group)
    db.commit()
    _lesson(admin_client, "Перший урок", f"club:{south}")
    _lesson(admin_client, "Другий урок", f"club:{north}")
    _lesson(admin_client, "Третій урок", f"group:{group.id}")
    assert set_level(admin_client, seed, "lesson", "read") == 204
    assert set_level(admin_client, seed, "training.group", "read") == 204

    page = coach_client.get("/lessons").text
    assert "Клуб: Південь" in page and "Другий урок" in page and "Третій урок" in page
    assert "Північ" not in page and "Ранкова" not in page
    page = admin_client.get("/lessons").text
    assert "Клуб: Північ" in page and "Група: Ранкова" in page

    # The library costs the same number of statements however many lessons are for
    # member clubs and groups: their names are read once, not per lesson.
    paths = ("/api/v1/lessons", "/lessons")
    before = [_statements(c, p) for c in (admin_client, coach_client) for p in paths]
    for n in range(12):
        target = (f"club:{north}", f"club:{south}", f"group:{group.id}")[n % 3]
        _lesson(admin_client, f"Ще урок {n}", target)
    after = [_statements(c, p) for c in (admin_client, coach_client) for p in paths]
    assert after == before


# ---- a member club that is switched off, deleted, restored -------------------------------


def test_lessons_follow_a_member_club_switched_off_deleted_and_restored(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    south = club(admin_client, "Південь", [seed.coach.id])
    kid = _athlete(admin_client, "Південний", _born(20), south)
    cabinet = _join(app, _invite(admin_client, kid, "self")["url"], "south")
    assert set_level(admin_client, seed, "lesson", "write") == 204
    lesson = _lesson(coach_client, "Півдню", f"club:{south}")
    url = f"/api/v1/lessons/{lesson['id']}"
    assert _mine(cabinet, kid) == ["Півдню"]

    # Switched off: as with the club's announcements, the lesson still reaches the
    # cabinet. The club is not offered for a new lesson, but its coach can still change
    # the lesson and take it off (the form keeps the audience as an extra choice).
    r = admin_client.post(
        f"/admin/member-clubs/{south}",
        data={"name": "Південь", "color": "blue", "sort_order": "1", "coaches": [seed.coach.id]},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert _mine(cabinet, kid) == ["Півдню"]
    assert coach_client.get("/api/v1/lessons/audiences").json() == []
    _lesson(coach_client, "Вимкненому клубу", f"club:{south}", expect=422)
    assert _can_manage(coach_client) == {"Півдню": True}
    form = coach_client.get(f"/lessons/{lesson['id']}/edit")
    assert form.status_code == 200
    assert f'<option value="club:{south}" selected data-lesson-target-kept>' in form.text
    r = coach_client.post(
        f"/lessons/{lesson['id']}/edit",
        data={"title": "Півдню, нове", "url": lesson["url"], "target": f"club:{south}"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    assert coach_client.patch(url, json={"is_active": False}).status_code == 200
    assert _mine(cabinet, kid) == []
    assert coach_client.patch(url, json={"is_active": True}).status_code == 200
    assert _mine(cabinet, kid) == ["Півдню, нове"]

    # Deleted: the athlete is without a club until it is restored, and the lesson waits
    # in the library, where the administrator sees that its audience is gone.
    r = admin_client.post(f"/admin/member-clubs/{south}/delete", follow_redirects=False)
    assert r.status_code == 303
    assert _mine(cabinet, kid) == []
    assert "/my/lessons?a=" not in cabinet.get("/my").text
    assert coach_client.patch(url, json={"title": "x"}).status_code == 403
    page = admin_client.get("/lessons").text
    assert "Адресата вже немає" in page and "Клуб: Південь" not in page
    assert admin_client.post(f"{TRASH}/member_club/{south}/restore").status_code == 204
    assert _mine(cabinet, kid) == ["Півдню, нове"]
    assert coach_client.patch(url, json={"title": "Півдню"}).status_code == 200


def test_edit_form_keeps_an_audience_that_is_not_offered_any_more(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь")
    group = TrainingGroup(club_id=seed.club.id, member_club_id=south, name="Діти ранок")
    db.add(group)
    db.commit()
    lesson = _lesson(admin_client, "Групі", f"group:{group.id}")
    everybody = _lesson(admin_client, "Усім")
    disable_module(admin_client, "groups")

    # The form used to post an empty audience here and could not be saved.
    form = admin_client.get(f"/lessons/{lesson['id']}/edit").text
    kept = f'<option value="group:{group.id}" selected data-lesson-target-kept>'
    assert kept + "Група: Діти ранок</option>" in form
    r = admin_client.post(
        f"/lessons/{lesson['id']}/edit",
        data={"title": "Групі, нове", "url": lesson["url"], "target": f"group:{group.id}"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    saved = admin_client.get(f"/api/v1/lessons/{lesson['id']}").json()
    assert (saved["title"], saved["audience"], saved["audience_id"]) == (
        "Групі, нове",
        "group",
        group.id,
    )
    # It is kept, not offered: no new lesson for it, no extra choice where none is needed.
    _lesson(admin_client, "Нова групі", f"group:{group.id}", expect=422)
    assert "data-lesson-target-kept" not in admin_client.get("/lessons/new").text
    assert (
        "data-lesson-target-kept" not in admin_client.get(f"/lessons/{everybody['id']}/edit").text
    )


# ---- many at once: limits, and a coach's audiences ---------------------------------------


def test_bulk_add_is_limited_and_keeps_to_the_coach_s_audiences(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    # A text that is too long is refused whole and not sent back.
    huge = "Урок | https://youtu.be/" + "x" * 120_000
    r = admin_client.post(f"{BULK}?dry_run=true", json={"text": huge, "target": "all"})
    assert r.status_code == 422 and r.json()["errors"] == {"text": "lessons.error.bulk_long"}
    page = admin_client.post(
        "/lessons/bulk", data={"text": huge, "target": "all", "action": "preview"}
    )
    assert page.status_code == 422 and "x" * 100 not in page.text
    assert "Забагато тексту" in page.text
    # One endless line is reported in a few words, not echoed.
    line = "Н" * 50_000 + " | https://youtu.be/" + "a" * 20_000 + " | " + "р" * 10_000
    r = admin_client.post(f"{BULK}?dry_run=true", json={"text": line, "target": "all"})
    assert r.status_code == 200, r.text
    (row,) = r.json()["rows"]
    assert row["error"] == "lessons.error.too_long"
    assert max(len(row[k]) for k in ("title", "url", "section")) <= 300
    page = admin_client.post(
        "/lessons/bulk", data={"text": "Урок | https://vimeo.com/" + "v" * 5000, "target": "all"}
    )
    assert page.status_code == 200 and 'data-bulk-row="bad"' in page.text
    assert page.text.count("v" * 2501) == 1  # in the text box only, not in the table again
    # More lines than one go takes.
    many = "\n".join(f"Урок {n} | https://youtu.be/{_vid(n)}" for n in range(201))
    r = admin_client.post(BULK, json={"text": many, "target": "all"})
    assert r.status_code == 422 and r.json()["errors"] == {"text": "lessons.error.bulk_many"}
    assert db.scalar(select(func.count(Lesson.id))) == 0

    # A coach adds many for the coach's own member club only.
    south = club(admin_client, "Південь", [seed.coach.id])
    north = club(admin_client, "Північ")
    text = f"Перший | {YT.format(_vid(1))} | Розминка"
    assert (
        coach_client.post(BULK, json={"text": text, "target": f"club:{south}"}).status_code == 403
    )
    assert set_level(admin_client, seed, "lesson", "write") == 204
    for target in ("all", f"club:{north}", "club:nope", ""):
        r = coach_client.post(BULK, json={"text": text, "target": target})
        assert r.status_code == 422, target
        assert r.json()["errors"] == {"target": "lessons.error.target"}, target
    r = coach_client.post(BULK, json={"text": text, "target": f"club:{south}"})
    assert r.status_code == 200 and r.json()["created"] == 1, r.text
    (made,) = admin_client.get("/api/v1/lessons").json()
    assert (made["title"], made["audience"], made["audience_id"]) == ("Перший", "club", south)


def test_link_is_checked_again_when_a_lesson_is_changed(admin_client: TestClient) -> None:
    lesson = _lesson(admin_client, "Урок", url=YT.format("abcdefghijk"))
    url = f"/api/v1/lessons/{lesson['id']}"
    for bad, key in (
        ("javascript:alert(1)", "lessons.error.url_https"),
        ("https://youtube.com.evil.example/watch?v=abcdefghijk", "lessons.error.url_host"),
        ("https://www.youtube.com/redirect?q=https://evil.example", "lessons.error.url_form"),
        ('https://youtu.be/abcdefghijk"onclick=alert(1)', "lessons.error.url_form"),
        ("", "lessons.error.url_empty"),
    ):
        r = admin_client.patch(url, json={"url": bad})
        assert r.status_code == 422 and r.json()["errors"] == {"url": key}, bad
        page = admin_client.post(
            f"/lessons/{lesson['id']}/edit", data={"title": "Урок", "url": bad, "target": "all"}
        )
        assert page.status_code == 422, bad
    assert admin_client.get(url).json()["url"] == "https://www.youtube.com/watch?v=abcdefghijk"
    # Google's resource key survives the canonical form; the tracking does not.
    r = admin_client.patch(
        url, json={"url": DRIVE.format("1AbCdEfGhIjKlMnOp") + "&resourcekey=0-AbC_123"}
    )
    assert r.status_code == 200 and r.json()["provider"] == "drive"
    assert r.json()["url"] == (
        "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOp/view?resourcekey=0-AbC_123"
    )


# ---- deleting: the trash, the audit log --------------------------------------------------


def test_deleted_lessons_and_sections_come_back_from_the_trash(
    app: FastAPI, admin_client: TestClient
) -> None:
    kid = _athlete(admin_client, "Глядач", _born(20))
    cabinet = _join(app, _invite(admin_client, kid, "self")["url"], "viewer")
    section = admin_client.post("/api/v1/lesson-sections", json={"name": "Захисти"}).json()
    lesson = _lesson(admin_client, "Захист від проходу", section_id=section["id"])
    mark = f"/api/v1/my/athletes/{kid}/lessons/{lesson['id']}/watched"
    assert cabinet.put(mark).status_code == 204

    assert admin_client.delete(f"/api/v1/lessons/{lesson['id']}").status_code == 204
    assert _mine(cabinet, kid) == []
    items = admin_client.get(TRASH).json()["items"]
    assert [(i["kind"], i["title"], i["restorable"]) for i in items] == [
        ("lesson", "Захист від проходу · Захисти", True)
    ]
    assert admin_client.post(f"{TRASH}/lesson/{lesson['id']}/restore").status_code == 204
    # The lesson is back in its section, and the "watched" marks were kept with it.
    back = cabinet.get(f"/api/v1/my/athletes/{kid}/lessons").json()
    assert [(x["title"], x["section"], x["watched"]) for x in back] == [
        ("Захист від проходу", "Захисти", True)
    ]
    assert admin_client.get("/api/v1/lessons").json()[0]["watched"] == 1

    # A deleted section leaves its lessons in the library and comes back empty; not at
    # all while a live section has taken its name (the table has no unique index).
    assert admin_client.delete(f"/api/v1/lesson-sections/{section['id']}").status_code == 204
    again = admin_client.post("/api/v1/lesson-sections", json={"name": "ЗАХИСТИ"}).json()
    r = admin_client.post(f"{TRASH}/lesson_section/{section['id']}/restore")
    assert r.status_code == 422
    assert r.json()["detail"]["errors"] == {"_": "lessons.error.section_taken"}
    r = admin_client.patch(f"/api/v1/lesson-sections/{again['id']}", json={"name": "У стійці"})
    assert r.status_code == 200
    assert admin_client.post(f"{TRASH}/lesson_section/{section['id']}/restore").status_code == 204
    names = sorted(s["name"] for s in admin_client.get("/api/v1/lesson-sections").json())
    assert names == ["Захисти", "У стійці"]
    assert admin_client.get(f"/api/v1/lessons/{lesson['id']}").json()["section_id"] is None
    assert admin_client.get(TRASH).json()["items"] == []


def test_deleting_a_section_detaches_every_lesson_and_the_audit_log_has_it(
    admin_client: TestClient,
) -> None:
    section = admin_client.post("/api/v1/lesson-sections", json={"name": "Розминка"}).json()
    live = _lesson(admin_client, "Живий", section_id=section["id"])
    gone = _lesson(admin_client, "У кошику", section_id=section["id"])
    assert admin_client.delete(f"/api/v1/lessons/{gone['id']}").status_code == 204
    assert admin_client.delete(f"/api/v1/lesson-sections/{section['id']}").status_code == 204

    assert admin_client.get(f"/api/v1/lessons/{live['id']}").json()["section_id"] is None
    log = admin_client.get(
        "/api/v1/admin/audit", params={"entity_type": "lesson", "action": "update"}
    ).json()
    changed = {row["entity_id"]: row["changes"] for row in log}
    assert changed[live["id"]]["section_id"] == [section["id"], None]
    assert changed[gone["id"]]["section_id"] == [section["id"], None]
    # The lesson that was in the trash comes back without the dead section, so the API
    # can change it (a dead section id would be refused as "not in the list").
    assert admin_client.post(f"{TRASH}/lesson/{gone['id']}/restore").status_code == 204
    r = admin_client.patch(f"/api/v1/lessons/{gone['id']}", json={"title": "Повернений"})
    assert r.status_code == 200 and r.json()["section_id"] is None


# ---- another club of the same installation ------------------------------------------------


def test_another_club_s_lessons_and_sections_do_not_exist_here(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    other = Club(name="Інший клуб", slug="other")
    db.add(other)
    db.flush()
    section = LessonSection(club_id=other.id, name="Чужий розділ", sort_order=10)
    their_club = MemberClub(club_id=other.id, name="Чужий клуб")
    db.add_all([section, their_club])
    db.flush()
    their_group = TrainingGroup(club_id=other.id, member_club_id=their_club.id, name="Чужа група")
    link = parse_link(YT.format(_vid(1)))
    lesson, deleted = (
        Lesson(
            club_id=other.id,
            title=title,
            url=link.url,
            provider=link.provider,
            ref=link.ref,
            section_id=section.id,
            audience="all",
            deleted_at=deleted_at,
        )
        for title, deleted_at in (("Чужий урок", None), ("Чужий видалений", utcnow()))
    )
    db.add_all([their_group, lesson, deleted])
    db.commit()
    kid = _athlete(admin_client, "Свій", _born(20))
    cabinet = _join(app, _invite(admin_client, kid, "self")["url"], "own")

    assert admin_client.get("/api/v1/lessons?inactive=true").json() == []
    assert admin_client.get("/api/v1/lesson-sections?inactive=true").json() == []
    assert "Чуж" not in admin_client.get("/lessons?show=all").text
    for method, path, body in (
        ("GET", f"/api/v1/lessons/{lesson.id}", None),
        ("PATCH", f"/api/v1/lessons/{lesson.id}", {"title": "x"}),
        ("DELETE", f"/api/v1/lessons/{lesson.id}", None),
        ("PATCH", f"/api/v1/lesson-sections/{section.id}", {"name": "x"}),
        ("DELETE", f"/api/v1/lesson-sections/{section.id}", None),
        ("GET", f"/lessons/{lesson.id}/edit", None),
        ("POST", f"/lessons/{lesson.id}/delete", None),
        ("POST", f"/lessons/sections/{section.id}/delete", None),
        ("POST", f"{TRASH}/lesson/{deleted.id}/restore", None),
    ):
        assert admin_client.request(method, path, json=body).status_code == 404, (method, path)
    # Nothing of the other club can be named in a lesson of this one.
    _lesson(admin_client, "У чужому розділі", section_id=section.id, expect=422)
    _lesson(admin_client, "Чужому клубу", f"club:{their_club.id}", expect=422)
    _lesson(admin_client, "Чужій групі", f"group:{their_group.id}", expect=422)
    assert admin_client.get(TRASH).json()["items"] == []
    # The cabinets of this club do not get the other club's lesson "for everybody".
    assert _mine(cabinet, kid) == []
    r = cabinet.put(f"/api/v1/my/athletes/{kid}/lessons/{lesson.id}/watched")
    assert r.status_code == 404
    # The same section name here is this club's own section.
    text = f"Свій урок | {YT.format(_vid(2))} | Чужий розділ"
    r = admin_client.post(BULK, json={"text": text, "target": "all"})
    assert r.status_code == 200 and r.json()["rows"][0]["new_section"] is True
    (mine,) = admin_client.get("/api/v1/lesson-sections").json()
    assert mine["id"] != section.id
    db.expire_all()
    theirs = db.get(Lesson, lesson.id), db.get(LessonSection, section.id)
    assert theirs[0] is not None and theirs[0].deleted_at is None
    assert theirs[1] is not None and theirs[1].name == "Чужий розділ"


def test_the_library_is_filtered_by_section_discipline_and_level(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    sport, other = (discipline(admin_client, n) for n in (0, 1))
    section = admin_client.post("/api/v1/lesson-sections", json={"name": "Розминка"}).json()["id"]
    one = _lesson(
        admin_client, "Об'єм плечей", section_id=section, discipline_id=sport, level="beginner"
    )
    two = _lesson(admin_client, "Захист 100%", discipline_id=other)

    def shown(**params: str) -> list[str]:
        page = admin_client.get("/lessons", params=params)
        assert page.status_code == 200
        return [x["title"] for x in (one, two) if str(escape(x["title"])) in page.text]

    assert shown() == ["Об'єм плечей", "Захист 100%"]
    assert shown(q="об\u2019єм") == shown(q="плечей обєм") == ["Об'єм плечей"]
    assert shown(q="100%") == ["Захист 100%"]
    assert shown(section=section) == shown(discipline=sport) == ["Об'єм плечей"]
    assert shown(section="none") == ["Захист 100%"]
    assert shown(level="beginner") == ["Об'єм плечей"]
    found = admin_client.get("/api/v1/lessons", params={"q": "об\u2019єм"}).json()
    assert [x["title"] for x in found] == ["Об'єм плечей"]
    # Whoever only reads is offered no lessons taken off.
    assert set_level(admin_client, seed, "lesson", "read") == 204
    page = coach_client.get("/lessons?show=all").text
    assert "Показати зняті" not in page and "Сховати зняті" not in page
