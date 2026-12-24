"""The filters of the lists of competitions, grading and insurance: what they find, what
the pages keep, and what a coach of another club never learns."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.modules.athletes.models import Athlete, Discipline
from app.modules.athletes.service import rebuild_search
from app.modules.competitions.models import Registration, Result, Tournament
from app.modules.insurance.models import InsurancePolicy
from app.modules.regalia.models import RankAward
from app.modules.sport.models import Federation, Rank
from tests.api.conftest_b import athlete, club, set_level
from tests.conftest import Seed, club_day, page_csrf

TODAY = club_day()
ROW = re.compile(r'class="[^"]*font-medium[^"]*" href="/athletes/\w{26}[^"]*">([^<]+)</a>')


def _html(client: TestClient, url: str) -> str:
    """The list itself: what the filters say of themselves is left out."""
    r = client.get(url)
    assert r.status_code == 200, (url, r.text[:300])
    for key in ("competitions.", "regalia.grading.", "insurance.page.", "filter."):
        assert f">{key}" not in r.text, (url, key)
    return re.split(r'<div id="results"', r.text)[1]


def _next(html: str) -> str:
    link = re.search(r'href="([^"]+)" rel="next"', html)
    assert link, "no next page"
    return link[1].replace("&amp;", "&")


@pytest.fixture
def clubs(admin_client: TestClient, seed: Seed) -> tuple[str, str]:
    return club(admin_client, "Дім", [seed.coach.id]), club(admin_client, "Чужий")


@contextmanager
def _counted() -> Iterator[list[str]]:
    seen: list[str] = []

    def watch(_c: Any, _cur: Any, statement: str, *_a: Any) -> None:
        seen.append(statement)

    engine = get_db().engine
    event.listen(engine, "before_cursor_execute", watch)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", watch)


# ---- tournaments --------------------------------------------------------------------------


def _tournament(db: Session, seed: Seed, name: str, starts_on: date, **over: Any) -> Tournament:
    t = Tournament(club_id=seed.club.id, name=name, starts_on=starts_on, **over)
    db.add(t)
    db.commit()
    return t


def test_tournaments_are_found(admin_client: TestClient, db: Session, seed: Seed) -> None:
    federation = Federation(club_id=seed.club.id, name="Федерація Проба", short_name="ФП")
    db.add(federation)
    db.flush()
    year = TODAY.year
    _tournament(db, seed, "Кубок Кам'янця", TODAY + timedelta(days=9), level="national")
    _tournament(db, seed, "Відкритий 100%", date(year - 2, 5, 5), location="Ґалич")
    _tournament(db, seed, "Осінній", date(year - 3, 9, 9), federation_id=federation.id)

    def names(query: str) -> set[str]:
        html = _html(admin_client, f"/tournaments?{query}")
        all_names = ("Кубок Кам&#39;янця", "Відкритий 100%", "Осінній")
        return {n for n in all_names if f">{n}</p>" in html}

    assert len(names("")) == 3
    assert names("q=КАМ’ЯН") == {"Кубок Кам&#39;янця"}
    assert names("q=галич") == {"Відкритий 100%"}
    assert names("q=%25") == {"Відкритий 100%"} and names("q=_") == set()
    assert names(f"year={year - 3}") == {"Осінній"}
    assert names("level=national") == {"Кубок Кам&#39;янця"}
    assert names(f"federation={federation.id}") == {"Осінній"}
    empty = _html(admin_client, "/tournaments?q=немає")
    assert 'href="/tournaments" data-filter-reset data-empty-actions' in empty
    # The new form stays folded: the club has tournaments, though none was found.
    page = admin_client.get("/tournaments?q=немає").text
    assert " open" not in re.findall(r'<details id="new-t"[^>]*>', page)[0]

    for n in range(23):
        _tournament(db, seed, f"Старий {n:02}", date(year - 5, 1, 1 + n))
    first = _html(admin_client, f"/tournaments?q=старий&year={year - 5}")
    assert first.count(">Старий ") == 20 and "Знайдено: 23" in first
    link = _next(first)
    assert f"year={year - 5}" in link and _html(admin_client, link).count(">Старий ") == 3


def test_how_many_take_part_needs_its_right(
    admin_client: TestClient, coach_client: TestClient, clubs: tuple[str, str], seed: Seed
) -> None:
    body = {"name": "Кубок", "starts_on": (TODAY + timedelta(days=5)).isoformat()}
    t = admin_client.post("/api/v1/tournaments", json=body).json()["id"]
    a = athlete(admin_client, "Учасник", clubs[0])
    r = admin_client.post(f"/api/v1/athletes/{a}/registrations", json={"tournament_id": t})
    assert r.status_code == 201, r.text
    set_level(admin_client, seed, "tournament", "read")
    assert "Кубок" in _html(coach_client, "/tournaments")
    assert "data-registered" not in coach_client.get("/tournaments").text
    assert "data-registered" not in coach_client.get(f"/tournaments/{t}").text
    assert coach_client.get(f"/api/v1/tournaments/{t}").json()["registrations"] is None
    assert coach_client.get("/api/v1/tournaments").json()[0]["registrations"] is None
    set_level(admin_client, seed, "athlete.results", "read")
    assert "data-registered" in coach_client.get("/tournaments").text
    assert coach_client.get(f"/api/v1/tournaments/{t}").json()["registrations"] == 1


def _people(db: Session, seed: Seed, member_club: str, *names: str) -> list[Athlete]:
    out = [
        Athlete(
            club_id=seed.club.id,
            member_club_id=member_club,
            last_name=name,
            first_name="Тест",
            birth_date=date(1995, 5, 5),
            status="active",
        )
        for name in names
    ]
    for a in out:
        rebuild_search(a)
    db.add_all(out)
    db.commit()
    return out


def test_the_page_of_a_tournament(
    admin_client: TestClient,
    coach_client: TestClient,
    clubs: tuple[str, str],
    db: Session,
    seed: Seed,
) -> None:
    home, away = clubs
    t = _tournament(db, seed, "Кубок", TODAY + timedelta(days=5))

    def enter(people: list[Athlete]) -> None:
        for a in people:
            one = {"club_id": seed.club.id, "athlete_id": a.id, "tournament_id": t.id}
            db.add(Registration(**one, weight_class="-70"))
            db.add(Result(**one, event_name=t.name, event_date=TODAY, place=1))
        db.commit()

    enter(_people(db, seed, home, "Мар'яненко", "Бойко"))
    enter(_people(db, seed, away, "Чужинець"))
    url = f"/tournaments/{t.id}"

    def names(client: TestClient, query: str) -> list[str]:
        return re.findall(r"basis-full[^>]*>([^<]+)</a>", _html(client, f"{url}?{query}"))

    assert len(names(admin_client, "")) == 3
    assert names(admin_client, "q=мар’ян") == ["Мар&#39;яненко Тест"]
    assert names(admin_client, f"club={away}") == ["Чужинець Тест"]
    html = _html(admin_client, f"{url}?q=бойко")
    results = html.split('id="tournament-results"')[1].split("<details")[0]
    assert "Бойко" in results and "Чужинець" not in results
    assert html.count("Немає страховки на дати турніру") == 1

    # A change of a row comes back to the same filter.
    reg = db.scalars(select(Registration.id)).first()
    data = {"csrf_token": page_csrf(admin_client, url), "status": "confirmed"}
    data |= {"back.q": "бойко", "back.club": home}
    r = admin_client.post(f"{url}/registrations/{reg}/status", data=data, follow_redirects=False)
    assert r.status_code == 303 and f"&club={home}#registrations" in r.headers["location"]
    assert 'name="back.q" value="бойко"' in html

    for resource in ("tournament", "athlete.results", "athlete.core"):
        set_level(admin_client, seed, resource, "read")
    assert len(names(coach_client, "")) == 2
    for query in ("q=чужин", f"club={away}"):
        assert "Чужинець" not in _html(coach_client, f"{url}?{query}")
    # The club of an athlete is not told without the right to read athletes.
    set_level(admin_client, seed, "athlete.core", "none")
    assert 'name="club"' not in coach_client.get(url).text.split('id="results"')[0]
    assert len(names(coach_client, f"club={home}&q=бойко")) == 1

    # The number of queries does not follow the number of rows.
    admin_client.get(url)
    with _counted() as few:
        admin_client.get(url)
    enter(_people(db, seed, home, *(f"Багато{n:02}" for n in range(25))))
    admin_client.get(url)
    with _counted() as many:
        assert len(names(admin_client, "")) == 28
    assert len(many) <= len(few), (len(few), len(many))


# ---- results ------------------------------------------------------------------------------


def test_results_are_found(
    admin_client: TestClient,
    coach_client: TestClient,
    clubs: tuple[str, str],
    db: Session,
    seed: Seed,
) -> None:
    home, away = clubs
    admin_client.get("/api/v1/disciplines")
    codes = {d.code: d.id for d in db.scalars(select(Discipline))}
    cup = _tournament(db, seed, "Кубок", TODAY - timedelta(days=9), level="national")
    one, two, foreign = [
        *_people(db, seed, home, "Мар'яненко", "Бойко"),
        *_people(db, seed, away, "Чужинець"),
    ]
    old = date(TODAY.year - 3, 3, 3)

    def add(a: Athlete, day: date, place: int, **over: Any) -> None:
        one = {"club_id": seed.club.id, "athlete_id": a.id, "event_name": "Старт", **over}
        db.add(Result(event_date=day, place=place, fights=2, wins=1, losses=1, **one))

    add(one, old, 1, discipline_id=codes["grappling_gi"])
    add(two, cup.starts_on, 0, tournament_id=cup.id, discipline_id=codes["bjj_gi"])
    add(foreign, old, 2)
    db.commit()

    def names(client: TestClient, query: str) -> set[str]:
        return {n.removesuffix(" Тест") for n in ROW.findall(_html(client, f"/results?{query}"))}

    one_, two_, foreign_ = "Мар&#39;яненко", "Бойко", "Чужинець"
    assert names(admin_client, "") == {one_, two_, foreign_}
    assert names(admin_client, "q=мар’ян") == {one_}
    assert names(admin_client, f"year={old.year}") == {one_, foreign_}
    assert names(admin_client, f"discipline={codes['grappling']}") == {one_}  # its variant
    assert names(admin_client, "place=medal") == {one_, foreign_}
    assert names(admin_client, "place=0") == {two_}
    assert names(admin_client, "level=national") == {two_}
    assert names(admin_client, f"tournament={cup.id}") == {two_}
    assert names(admin_client, f"club={away}") == {foreign_}
    assert names(admin_client, "f.years.max=5") == set()
    # The summary is of what was found.
    html = _html(admin_client, "/results?q=бойко")
    assert "Знайдено: 1" in html

    set_level(admin_client, seed, "athlete.results", "read")
    assert names(coach_client, "") == {one_, two_}
    for query in ("q=чужин", f"club={away}", "place=2"):
        assert foreign_ not in names(coach_client, query)
    # Without the rights to tournaments and athletes their filters neither stand nor filter.
    bar = coach_client.get("/results").text.split('id="results"')[0]
    for field in ("level", "tournament", "club", "f.years.min"):
        assert f'name="{field}"' not in bar
    query = f"level=national&tournament={cup.id}&club={away}&f.years.max=5"
    assert names(coach_client, query) == {one_, two_}

    for n in range(24):
        add(two, old - timedelta(days=n), 3)
    db.commit()
    first = _html(admin_client, "/results?q=бойко&place=3")
    assert len(ROW.findall(first)) == 20 and "Знайдено: 24" in first
    second = _html(admin_client, _next(first))
    assert len(ROW.findall(second)) == 4
    # No query for the athlete of a row.
    for a in _people(db, seed, home, *(f"Ряд{n:02}" for n in range(18))):
        add(a, TODAY, 1)
    db.commit()
    admin_client.get("/results?q=бойко")
    with _counted() as same:
        admin_client.get("/results?q=бойко")
    with _counted() as different:
        admin_client.get("/results?q=тест")
    assert len(different) <= len(same), (len(same), len(different))


# ---- grading ------------------------------------------------------------------------------


def test_grading_is_searched(
    admin_client: TestClient,
    coach_client: TestClient,
    clubs: tuple[str, str],
    db: Session,
    seed: Seed,
) -> None:
    home, away = clubs
    admin_client.get("/grading")  # makes the belts of the club
    db.rollback()  # the session reads what was written since it began
    ranks = {
        r.sort_order: r
        for r in db.scalars(select(Rank).where(Rank.scale == "bjj").order_by(Rank.sort_order))
    }
    low, second, top = sorted(ranks)[0], sorted(ranks)[1], sorted(ranks)[-1]

    def wear(a: Athlete, rank: int) -> None:
        day = TODAY - timedelta(days=9)
        one = {"club_id": seed.club.id, "athlete_id": a.id, "rank_id": ranks[rank].id}
        db.add(RankAward(**one, awarded_on=day))

    one, two, highest = _people(db, seed, home, "Мар'яненко", "Бойко", "Майстер")
    [foreign] = _people(db, seed, away, "Чужинець")
    for a, rank in ((one, low), (two, second), (highest, top), (foreign, second)):
        wear(a, rank)
    db.commit()

    def names(client: TestClient, query: str) -> set[str]:
        html = _html(client, f"/grading?show=all&{query}")
        return {n.removesuffix(" Тест") for n in ROW.findall(html)}

    assert names(admin_client, "") == {"Мар&#39;яненко", "Бойко", "Чужинець"}
    assert names(admin_client, "q=мар’ян") == {"Мар&#39;яненко"}
    assert names(admin_client, f"belt={ranks[second].id}") == {"Бойко", "Чужинець"}
    assert names(admin_client, f"belt={ranks[second].id}&club={home}") == {"Бойко"}
    assert names(admin_client, "f.years.max=5") == set()
    bar = admin_client.get("/grading").text.split('id="results"')[0]
    assert ranks[low].id in bar and ranks[top].id not in bar

    set_level(admin_client, seed, "athlete.regalia", "read")
    assert names(coach_client, "") == {"Мар&#39;яненко", "Бойко"}
    for query in ("q=чужин", f"club={away}", f"belt={ranks[second].id}"):
        assert "Чужинець" not in names(coach_client, query)
    assert names(coach_client, "f.years.max=5") == {"Мар&#39;яненко", "Бойко"}

    for a in _people(db, seed, home, *(f"Багато{n:02}" for n in range(23))):
        wear(a, low)
    db.commit()
    first = _html(admin_client, f"/grading?show=all&q=багато&belt={ranks[low].id}")
    assert first.count("data-grading-state=") == 20
    link = _next(first)
    assert "show=all" in link and "belt=" in link
    assert _html(admin_client, link).count("data-grading-state=") == 3


# ---- insurance ----------------------------------------------------------------------------


def test_policies_are_found(
    admin_client: TestClient,
    coach_client: TestClient,
    clubs: tuple[str, str],
    db: Session,
    seed: Seed,
) -> None:
    home, away = clubs
    one, two, _bare = _people(db, seed, home, "Мар'яненко", "Бойко", "Безполісний")
    [foreign] = _people(db, seed, away, "Чужинець")

    def insure(a: Athlete, provider: str, days: int) -> None:
        until = TODAY + timedelta(days=days)
        ids = {"club_id": seed.club.id, "athlete_id": a.id}
        db.add(InsurancePolicy(**ids, provider=provider, valid_until=until))

    insure(one, "Оберіг", 100)
    insure(two, "ОБЕРІГ", 10)
    insure(foreign, "Чужа каса", 100)
    db.commit()

    def names(client: TestClient, query: str) -> set[str]:
        html = _html(client, f"/insurance?{query}")
        return set(re.findall(r'break-words">([^<]+) Тест</span>', html))

    one_ = "Мар&#39;яненко"
    assert names(admin_client, "") == {one_, "Бойко", "Безполісний", "Чужинець"}
    assert names(admin_client, "q=мар’ян") == {one_}
    assert names(admin_client, f"club={away}") == {"Чужинець"}
    page = admin_client.get("/insurance").text
    [insurer] = re.findall(r'name="insurer" value="(оберіг)"', page, re.IGNORECASE)  # one choice
    assert names(admin_client, f"insurer={insurer}") == {one_, "Бойко"}
    until = TODAY + timedelta(days=50)
    assert names(admin_client, f"until.max={until}") == {"Бойко"}
    assert names(admin_client, f"until.min={until}&club={home}") == {one_}
    assert names(admin_client, f"status=expiring&insurer={insurer}") == {"Бойко"}
    # A tab keeps the filter; nobody at all: the way back is everybody.
    html = _html(admin_client, f"/insurance?status=expired&club={home}")
    assert f'href="/insurance?club={home}" data-empty-actions' in html
    html = _html(admin_client, "/insurance?q=немає")
    assert 'href="/insurance" data-filter-reset data-empty-actions' in html

    set_level(admin_client, seed, "athlete.insurance", "read")
    assert names(coach_client, "") == {one_, "Бойко", "Безполісний"}
    assert "Чужа каса" not in coach_client.get("/insurance").text
    for query in ("q=чужин", f"club={away}", "insurer=Чужа+каса", f"until.min={until}"):
        assert "Чужинець" not in names(coach_client, query)
    assert len(names(coach_client, "f.years.max=5")) == 3  # no right to ages, no filter

    _people(db, seed, home, *(f"Багато{n:02}" for n in range(22)))
    first = _html(admin_client, "/insurance?status=none&q=багато")
    assert "Знайдено: 22" in first
    link = _next(first)
    assert "status=none" in link and _html(admin_client, link).count("data-open-row") == 2
