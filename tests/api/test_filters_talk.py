"""The filter bar of the lists of «Зв'язок» and of «Потребує уваги»: the chats, the
conversations of the bot, the broadcasts with their recipients, the answers of a poll."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.modules.athletes.models import Athlete
from app.modules.athletes.service import search_names
from app.modules.medical.models import MedicalCertificate
from app.modules.messages.models import CabinetMessage
from app.modules.telegram_hub.models import TgConversation
from tests.api.broadcast_helpers import body, draft, person, send
from tests.api.conftest_b import club, set_level
from tests.api.polls_helpers import ask, vote
from tests.api.test_competitions import _tournament
from tests.api.test_filters_admin import queries
from tests.api.test_polls import _expire, _one
from tests.conftest import Seed, club_day


def _athletes(db: Session, seed: Seed, names: list[str], home: str | None = None) -> list[Athlete]:
    made = [
        Athlete(
            club_id=seed.club.id,
            last_name=last,
            first_name="Тест",
            search_text=search_names(last, "Тест", None, None),
            birth_date=club_day() - timedelta(days=9000),
            member_club_id=home,
        )
        for last in names
    ]
    db.add_all(made)
    db.commit()
    return made


# ---- the chats with the cabinets -----------------------------------------------------------


def _write(db: Session, seed: Seed, people: list[Athlete], *, staff: bool = False) -> None:
    """One message in the thread of each, the first person's is the latest."""
    now = utcnow()
    db.add_all(
        CabinetMessage(
            club_id=seed.club.id,
            athlete_id=a.id,
            author_name="Хтось",
            from_staff=staff,
            body="Добрий день",
            created_at=now - timedelta(minutes=n + 1),
        )
        for n, a in enumerate(people)
    )
    db.commit()


def _threads(html: str) -> list[str]:
    part = html.split("data-message-threads", 1)[1].split("</section>", 1)[0]
    return re.findall(r'href="/messages/(\w{26})', part)


def test_chats_by_name_unread_and_page(admin_client: TestClient, db: Session, seed: Seed) -> None:
    asked = _athletes(db, seed, ["В'юн", *(f"Читач{n:02}" for n in range(24))])
    answered = _athletes(db, seed, ["Відповів"])
    quiet = _athletes(db, seed, ["В'юнченко"])
    _write(db, seed, asked)
    _write(db, seed, answered, staff=True)

    page = admin_client.get("/messages?unread=yes").text
    assert _threads(page) == [a.id for a in asked[:20]] and "unread=yes&amp;page=2" in page
    rest = admin_client.get("/messages?unread=yes&page=2").text
    assert _threads(rest) == [a.id for a in asked[20:]]
    assert answered[0].id not in rest

    # The thread there is, and the person nobody has written with yet.
    found = admin_client.get("/messages", params={"q": "в’юн"}).text
    assert _threads(found) == [asked[0].id]
    start = found.split("data-message-found", 1)[1].split("</section>", 1)[0]
    assert quiet[0].id in start and asked[0].id not in start
    nobody = admin_client.get("/messages?q=немає").text
    assert _threads(nobody) == [] and "data-filter-reset" in nobody

    # A thread is opened with the filters left as they were.
    opened = admin_client.get(f"/messages/{asked[1].id}?unread=yes").text
    assert "data-message-form" in opened and f"/messages/{asked[2].id}?unread=yes" in opened


def test_chats_of_another_club_are_not_found(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    mine = _athletes(db, seed, ["Спільний"], home)
    foreign = _athletes(db, seed, ["Спільний"], club(admin_client, "Чужий"))
    _write(db, seed, mine + foreign)
    for resource in ("athlete.core", "message"):
        assert set_level(admin_client, seed, resource, "read") < 300
    for query in ("", "?q=спільний", "?unread=yes"):
        page = coach_client.get(f"/messages{query}").text
        assert _threads(page) == [mine[0].id] and foreign[0].id not in page, query


# ---- the conversations of the bot ----------------------------------------------------------


def _talks(db: Session, seed: Seed, rows: list[dict[str, Any]]) -> list[TgConversation]:
    now = utcnow()
    made = [
        TgConversation(
            club_id=seed.club.id,
            chat_id=str(9000 + n),
            last_message_at=now - timedelta(minutes=n),
            **row,
        )
        for n, row in enumerate(rows)
    ]
    db.add_all(made)
    db.commit()
    return made


def _shown(html: str) -> list[str]:
    return re.findall(r'data-conversation="([^"]+)"', html)


def test_bot_conversations_by_person_state_and_page(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    person_ = _athletes(db, seed, ["Лук'яненко"])[0]
    rows: list[dict[str, Any]] = [{"name": f"Чат {n:03}", "unread": 1} for n in range(24)]
    linked = {"entity_type": "athlete", "entity_id": person_.id, "unread": 0}
    rows += [{"name": "Nick", "username": "someone", "last_text": "Дякую, Іване", **linked}]
    talks = _talks(db, seed, rows)
    last = talks[-1].id

    first = admin_client.get("/telegram?unread=true").text
    assert _shown(first) == [c.id for c in talks[:20]] and "unread=true&amp;page=2" in first
    assert _shown(admin_client.get("/telegram?unread=true&page=2").text) == [
        c.id for c in talks[20:24]
    ]
    for q in ("лук’ян", "SOMEONE", "дякую"):
        assert _shown(admin_client.get("/telegram", params={"q": q}).text) == [last], q
    assert last not in _shown(admin_client.get("/telegram?linked=no&page=2").text)
    assert "Знайдено: 24" in admin_client.get("/telegram?linked=no").text
    # The open conversation stays beside the list that is searched.
    page = admin_client.get(f"/telegram?c={last}&q=чат").text
    assert last not in _shown(page) and "data-tg-messages" in page


def test_bot_conversations_ask_the_database_the_same_for_many(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    people = _athletes(db, seed, [f"Родина{n:02}" for n in range(15)])

    def rows(some: list[Athlete], start: int) -> None:
        now = utcnow()
        db.add_all(
            TgConversation(
                club_id=seed.club.id,
                chat_id=str(start + n),
                name="Чат",
                entity_type="guardian",
                entity_id=a.id,
                last_message_at=now,
            )
            for n, a in enumerate(some)
        )
        db.commit()

    rows(people[:2], 100)
    admin_client.get("/telegram?q=родина")
    with queries() as few:
        assert len(_shown(admin_client.get("/telegram?q=родина").text)) == 2
    rows(people[2:], 200)
    with queries() as many:
        assert len(_shown(admin_client.get("/telegram?q=родина").text)) == 15
    assert len(many) == len(few)


def test_a_coach_finds_no_conversation_of_others(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    mine = _athletes(db, seed, ["Однаковий"], home)[0]
    foreign = _athletes(db, seed, ["Однаковий"], club(admin_client, "Чужий"))[0]
    talks = _talks(
        db,
        seed,
        [
            {"name": "Чат", "entity_type": "athlete", "entity_id": mine.id},
            {"name": "Чат", "entity_type": "athlete", "entity_id": foreign.id},
            {"name": "Чат"},
        ],
    )
    for resource, level in (("athlete.contacts", "read"), ("telegram", "write")):
        assert set_level(admin_client, seed, resource, level) < 300
    # Without the right to those not linked the filter is not there and does nothing.
    for query in ("", "?q=чат", "?q=однаковий", "?linked=no"):
        page = coach_client.get(f"/telegram{query}").text
        assert _shown(page) == [talks[0].id], query
        assert 'name="linked"' not in page


# ---- the broadcasts ------------------------------------------------------------------------


def _listed(html: str) -> list[str]:
    return re.findall(r'data-broadcast="([^"]+)"', html)


def test_broadcasts_by_text_state_and_page(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Адресат", email="one@example.com")
    sent = send(admin_client, [a], title="Подяка", text="Дякуємо за п'ятницю.")
    drafts = [draft(admin_client, [a], title=f"Чернетка {n}") for n in range(51)]

    first = admin_client.get("/broadcasts?status=draft").text
    assert _listed(first) == drafts[:0:-1] and "status=draft&amp;page=2" in first
    assert _listed(admin_client.get("/broadcasts?status=draft&page=2").text) == drafts[:1]
    for q in ("п’ятниц", "ПОДЯКА"):
        assert _listed(admin_client.get("/broadcasts", params={"q": q}).text) == [sent], q
    nothing = admin_client.get("/broadcasts?q=подяка&status=draft").text
    assert _listed(nothing) == [] and "data-filter-reset" in nothing

    # A coach sees only the own ones, whatever is asked.
    assert set_level(admin_client, seed, "broadcast", "read") < 300
    assert _listed(coach_client.get("/broadcasts?q=подяка").text) == []


def test_broadcasts_name_the_tournaments_in_one_query(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    cups = [_tournament(admin_client, name=f"Кубок {n}")["id"] for n in range(6)]

    def about(some: list[str]) -> None:
        for cup in some:
            values = body([], selection={"tournaments": [cup]})
            assert admin_client.post("/api/v1/broadcasts", json=values).status_code == 201

    about(cups[:1])
    admin_client.get("/broadcasts")
    with queries() as few:
        assert "Кубок 0" in admin_client.get("/broadcasts").text
    about(cups[1:])
    with queries() as many:
        assert "Кубок 5" in admin_client.get("/broadcasts").text
    assert len(many) == len(few)


def test_recipients_of_a_broadcast_by_name_and_page(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    for resource, level in (("athlete.core", "read"), ("broadcast", "write")):
        assert set_level(admin_client, seed, resource, level) < 300
    ids = [
        person(db, seed, name, email=f"p{n}@example.com", member_club=home)
        for n, name in enumerate(["Дем'янюк", *(f"Особа{n:02}" for n in range(51))])
    ]
    b = send(coach_client, ids)

    def rows(page: str) -> int:
        return page.count("data-recipient=")

    url = f"/broadcasts/{b}"
    first = coach_client.get(f"{url}?status=pending").text
    assert rows(first) == 50 and "status=pending&amp;page=2" in first
    assert rows(coach_client.get(f"{url}?status=pending&page=2").text) == 2
    found = coach_client.get(url, params={"q": "демянюк"}).text
    assert rows(found) == 1 and ids[0] in found
    nobody = coach_client.get(f"{url}?q=дем&status=sent").text
    assert rows(nobody) == 0
    # The numbers of the tabs are of those found, on every tab.
    for page in (found, nobody):
        assert re.search(r'status=pending"[^>]*>[^<]*<span class="tabular-nums">1</span>', page)

    # The athlete goes to another club: the name finds nothing, and the number of those
    # left out does not follow the search.
    athlete = db.get(Athlete, ids[0])
    assert athlete is not None
    athlete.member_club_id = club(admin_client, "Інший")
    db.commit()
    for q in ("дем", "особа01"):
        page = coach_client.get(url, params={"q": q}).text
        assert rows(page) == (q == "особа01") and ids[0] not in page
        assert "data-hidden-people" in page


# ---- the answers of a poll -----------------------------------------------------------------


def _part(html: str, hook: str) -> str:
    return html.split(hook, 1)[1].split("</section>", 1)[0] if hook in html else ""


def test_answers_of_a_poll_by_name(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    first, cabinet = _one(app, db, seed, "Мар'янко", "7401")
    second, _ = _one(app, db, seed, "Мовчун", "7402")
    poll = ask(admin_client, [first, second])
    vote(cabinet, first, poll, 0)
    url = f"/polls/{poll}"

    page = admin_client.get(f"{url}?answer=no").text
    assert "Мовчун" in _part(page, "data-poll-waiting") and "data-poll-answers" not in page
    page = admin_client.get(url, params={"q": "марянко"}).text
    assert "Мар&#39;янко" in _part(page, "data-poll-answers") and "Мовчун" not in page
    # The totals are of the whole poll.
    assert "data-poll-table" in page
    page = admin_client.get(f"{url}?q=марянко&answer=no").text
    assert "Мар&#39;янко" not in _part(page, "data-poll-waiting") and "data-filter-reset" in page


def test_an_anonymous_poll_has_no_filters(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    people = [_one(app, db, seed, f"Таємний{n}", str(7500 + n)) for n in range(3)]
    poll = ask(admin_client, [a for a, _ in people], anonymous=True)
    vote(people[0][1], people[0][0], poll, 0)

    def content(query: str) -> str:
        r = admin_client.get(f"/polls/{poll}{query}")
        assert r.status_code == 200
        return r.text.split("data-poll=", 1)[1].split("</main>", 1)[0]

    asked = ("?q=Таємний0", "?answer=no", "?answer=yes", "?q=Таємний0&answer=no", "?q=немає")
    for closed in (False, True):
        if closed:
            for a, cabinet in people[1:]:
                vote(cabinet, a, poll, 1)
            _expire(db, poll)
        plain = content("")
        assert "data-filter-form" not in admin_client.get(f"/polls/{poll}").text
        assert "Таємний" not in plain and "Знайдено" not in plain
        # Not a letter of the answer depends on what is asked.
        for query in asked:
            assert content(query) == plain, query


# ---- what needs attention ------------------------------------------------------------------


def test_attention_by_name(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    away = club(admin_client, "Чужий")
    today = club_day()
    names = ["Д'яченко", *(f"Строк{n:02}" for n in range(17))]
    people = _athletes(db, seed, names, home) + _athletes(db, seed, ["Далекий"], away)
    db.add_all(
        MedicalCertificate(
            club_id=seed.club.id,
            athlete_id=a.id,
            issued_on=today - timedelta(days=300),
            valid_until=today + timedelta(days=10),
        )
        for a in people
    )
    db.commit()

    def subjects(html: str) -> int:
        return html.count('data-attention-item="medical')

    kind = re.search(
        r'data-attention-(?:filter|group)="(medical[^"]*)"', admin_client.get("/attention").text
    )
    assert kind is not None
    url = f"/attention?source={kind.group(1)}"
    found = admin_client.get("/attention", params={"q": "дяченко"}).text
    assert subjects(found) == 1 and "Знайдено: 1" in found
    many = admin_client.get(f"{url}&q=строк").text
    assert subjects(many) == 15 and "page=2" in many
    assert subjects(admin_client.get(f"{url}&q=строк&page=2").text) == 2
    nobody = admin_client.get("/attention?q=немає").text
    assert subjects(nobody) == 0 and "data-filter-reset" in nobody
    # The tabs count what is found.
    tab = r'data-attention-tab="open">[^<]*<span class="tabular-nums">(\d+)<'
    assert re.findall(tab, found) == ["1"] and re.findall(tab, nobody) == ["0"]

    for resource in ("athlete.core", "medical"):
        assert set_level(admin_client, seed, resource, "read") < 300
    assert subjects(coach_client.get("/attention?q=далекий").text) == 0
    assert subjects(coach_client.get("/attention", params={"q": "дяч"}).text) == 1
