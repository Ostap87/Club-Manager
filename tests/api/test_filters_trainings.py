"""The filter bar of the lists about trainings: the attendance journal, the groups with the
schedule and the plans, the private trainings, the absences, the lessons and the trials."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import User
from app.modules.athletes.models import Athlete
from app.modules.attendance.models import AttendanceMark, AttendanceSession
from app.modules.groups.service import CANDIDATES
from tests.api.conftest_b import athlete, club, disable_module, discipline, set_level
from tests.api.test_admin_rights import _signed_in, _staff
from tests.api.test_filters_admin import queries
from tests.api.test_groups import MONDAY, TODAY, _group, _members, _slot
from tests.api.test_session_changes import _change, _slot_id
from tests.conftest import Seed, page_csrf

JOURNAL = "/attendance/sessions"
GROUPS = "/schedule/groups"
PRIVATE = "/private-trainings"


def _get(client: TestClient, path: str, **params: Any) -> str:
    r = client.get(path, params=params)
    assert r.status_code == 200, r.text
    return r.text


def _found(html: str) -> int:
    match = re.search(r"data-results-count[^>]*>[^<]*?(\d+)", html)
    assert match, "no count of the results"
    return int(match.group(1))


def _offers(html: str, key: str) -> bool:
    return f'data-filter-group="{key}"' in html


# ---- the attendance journal --------------------------------------------------------------


def _held(client: TestClient, home: str, marks: list[str], **over: Any) -> str:
    body = {
        "member_club_id": home,
        "held_on": TODAY.isoformat(),
        "marks": [{"athlete_id": a, "status": "present"} for a in marks],
        **over,
    }
    r = client.post("/api/v1/attendance/sessions", json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _sessions(html: str) -> list[str]:
    return re.findall(r'href="/attendance/sessions/([0-9A-Z]{26})"', html)


def test_the_journal_finds_the_trainings_of_a_person(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    one = athlete(admin_client, "Мар'яненко", home, first="Соломія")
    two = athlete(admin_client, "Бойко", home, first="Іван")
    both = _held(admin_client, home, [one, two])
    alone = _held(admin_client, home, [two], held_on=(TODAY - timedelta(days=3)).isoformat())
    assert set(_sessions(_get(admin_client, JOURNAL))) == {both, alone}
    for typed in ("мар\u2019ян", "Соломія Мар'яненко", "МАРЯНЕНКО"):
        assert _sessions(_get(admin_client, JOURNAL, q=typed)) == [both], typed
    nobody = _get(admin_client, JOURNAL, q="100%")
    assert _sessions(nobody) == [] and "data-filter-reset" in nobody
    assert "data-empty-actions" not in nobody


def test_the_journal_is_filtered_by_group_discipline_coach_and_mine(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    home = club(admin_client, "Дім")
    sport, other = discipline(admin_client), discipline(admin_client, 1)
    a = athlete(admin_client, "Перший", home, [sport, other])
    kids = _group(admin_client, home, "Діти", discipline_id=sport)
    adults = _group(admin_client, home, "Дорослі", coach_user_id=seed.coach.id)
    _members(admin_client, kids["id"], a)
    _members(admin_client, adults["id"], a)
    of_kids = _held(admin_client, home, [a], source=f"group:{kids['id']}")
    of_adults = _held(admin_client, home, [a], source=f"group:{adults['id']}")
    loose = _held(admin_client, home, [a], discipline_id=other)
    for sid in (of_adults, loose):
        found = db.get(AttendanceSession, sid)
        assert found is not None
        found.coach_user_id = seed.coach.id
    db.commit()

    page = _get(admin_client, JOURNAL)
    assert all(_offers(page, k) for k in ("group", "dates", "discipline", "coach", "mine"))
    assert _sessions(_get(admin_client, JOURNAL, group=f"group:{kids['id']}")) == [of_kids]
    assert _sessions(_get(admin_client, JOURNAL, discipline=other)) == [loose]
    assert set(_sessions(_get(admin_client, JOURNAL, coach=seed.coach.id))) == {of_adults, loose}
    # Recorded by the viewer, or of a group they lead.
    assert _sessions(_get(admin_client, JOURNAL, mine="1")) == [of_kids]
    # A group nobody recorded a training of is not offered.
    _group(admin_client, home, "Порожня")
    assert "Порожня" not in _get(admin_client, JOURNAL)


def test_the_journal_turns_pages_in_the_database(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    home = club(admin_client, "Дім")
    a = athlete(admin_client, "Єдиний", home)
    rows = [
        AttendanceSession(
            club_id=seed.club.id, member_club_id=home, held_on=TODAY - timedelta(days=n)
        )
        for n in range(45)
    ]
    db.add_all(rows)
    db.flush()
    marks = [
        AttendanceMark(club_id=seed.club.id, session_id=s.id, athlete_id=a, status="present")
        for s in rows[:41]
    ]
    db.add_all(marks)
    db.commit()
    first = _get(admin_client, JOURNAL, q="єдиний")
    assert _found(first) == 41 and len(_sessions(first)) == 20
    assert f"q={quote('єдиний')}&amp;page=2" in first
    with queries() as seen:
        last = _get(admin_client, JOURNAL, q="єдиний", page="3")
    assert len(_sessions(last)) == 1
    # Neither the marks nor the other rows are read for a page.
    assert not [s for s in seen if "attendance_mark.status" in s and "count(" not in s.lower()]
    assert len(_sessions(_get(admin_client, JOURNAL, page="all"))) == 45


def test_a_coach_sees_and_finds_only_their_own_club_in_the_journal(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    north = club(admin_client, "Північ", [seed.coach.id])
    south = club(admin_client, "Південь")
    mine = athlete(admin_client, "Свій", north)
    foreign = athlete(admin_client, "Чужий", south)
    group = _group(admin_client, south, "Чужа група")
    _members(admin_client, group["id"], foreign)
    _held(admin_client, south, [foreign], source=f"group:{group['id']}")
    own = _held(admin_client, north, [mine])
    set_level(admin_client, seed, "attendance", "read")
    page = _get(coach_client, JOURNAL)
    assert _sessions(page) == [own] and "Чужа група" not in page and "Південь" not in page
    assert _sessions(_get(coach_client, JOURNAL, q="чужий")) == []
    # A value that is not offered is no filter.
    assert _sessions(_get(coach_client, JOURNAL, club=south)) == [own]
    assert _sessions(_get(coach_client, JOURNAL, group=f"group:{group['id']}")) == [own]
    # Without the contacts a phone finds nobody; the deleted are for an administrator.
    assert _sessions(_get(coach_client, JOURNAL, deleted="1")) == [own]


def test_the_journal_names_groups_only_by_right(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    a = athlete(admin_client, "Свій", home)
    group = _group(admin_client, home, "Таємна назва")
    _members(admin_client, group["id"], a)
    _held(admin_client, home, [a], source=f"group:{group['id']}")
    set_level(admin_client, seed, "attendance", "read")
    set_level(admin_client, seed, "training.group", "read")
    assert "Таємна назва" in _get(coach_client, JOURNAL)
    set_level(admin_client, seed, "training.group", "none")
    page = _get(coach_client, JOURNAL)
    assert "Таємна назва" not in page and not _offers(page, "group")
    disable_module(admin_client, "groups")
    assert "Таємна назва" not in _get(admin_client, JOURNAL)


def test_the_journal_does_not_offer_the_super_administrator(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім")
    a = athlete(admin_client, "Свій", home)
    held = _held(admin_client, home, [a])
    _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    page = _get(deputy, JOURNAL, coach=seed.admin.id)
    # The address itself is on the page (where the forms of the menu return to).
    assert _sessions(page) == [held] and f'value="{seed.admin.id}"' not in page
    assert _offers(_get(admin_client, JOURNAL), "coach")


# ---- groups, the schedule and the plans ----------------------------------------------------


def _cards(html: str) -> list[str]:
    return re.findall(r'data-group="([^"]+)"', html)


def test_groups_are_found_by_name_coach_discipline_and_free_places(
    admin_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім")
    sport, other = discipline(admin_client), discipline(admin_client, 1)
    a = athlete(admin_client, "Перший", home)
    full = _group(admin_client, home, "П'ятниця діти", capacity=1, discipline_id=sport)["id"]
    _members(admin_client, full, a)
    free = _group(
        admin_client, home, "Дорослі", capacity=5, discipline_id=other, coach_user_id=seed.coach.id
    )["id"]
    alone = _group(
        admin_client, home, "Ранок", responsible_user_id=None, coach_user_id=seed.admin.id
    )
    assert _cards(_get(admin_client, GROUPS, q="п\u2019ятн")) == [full]
    assert _cards(_get(admin_client, GROUPS, q="діти пятниця")) == [full]
    assert _cards(_get(admin_client, GROUPS, coach=seed.coach.id)) == [free]
    assert _cards(_get(admin_client, GROUPS, discipline=sport)) == [full]
    assert set(_cards(_get(admin_client, GROUPS, places="free"))) == {free, alone["id"]}
    assert set(_cards(_get(admin_client, GROUPS, mine="1"))) == {full, alone["id"]}
    nothing = _get(admin_client, GROUPS, q="вечір", show="all")
    assert _cards(nothing) == []
    assert re.search(
        r'btn-secondary mt-3" href="/schedule/groups\?show=all" data-filter-reset', nothing
    )


def test_groups_without_a_coach(admin_client: TestClient, seed: Seed, db: Session) -> None:
    home = club(admin_client, "Дім")
    _group(admin_client, home, "З тренером")
    assert not _offers(_get(admin_client, GROUPS), "leader")
    keeper = db.get(User, seed.coach.id)
    assert keeper is not None
    keeper.email = "keeper@example.com"  # a responsible person can be reached
    db.commit()
    alone = _group(admin_client, home, "Без", coach_user_id=None, responsible_user_id=keeper.id)[
        "id"
    ]
    assert _offers(_get(admin_client, GROUPS), "leader")
    assert _cards(_get(admin_client, GROUPS, leader="none")) == [alone]


def test_a_coach_filters_only_the_groups_of_their_club(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    north = club(admin_client, "Північ", [seed.coach.id])
    south = club(admin_client, "Південь")
    own = _group(admin_client, north, "Ранок своя", coach_user_id=seed.coach.id)["id"]
    _group(admin_client, south, "Ранок чужа")
    set_level(admin_client, seed, "training.group", "read")
    page = _get(coach_client, GROUPS, q="ранок", club=south, coach=seed.admin.id)
    assert _cards(page) == [own]
    assert "Південь" not in page and f'value="{seed.admin.id}"' not in page


def test_the_schedule_and_the_plans_by_coach_and_discipline(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    home = club(admin_client, "Дім")
    sport, other = discipline(admin_client), discipline(admin_client, 1)
    kids = _group(admin_client, home, "Діти", discipline_id=sport)["id"]
    adults = _group(
        admin_client, home, "Дорослі", discipline_id=other, coach_user_id=seed.coach.id
    )["id"]
    for g in (kids, adults):
        _slot(admin_client, g)

    def slots(**params: str) -> list[str]:
        return re.findall(r'data-slot="([^"]+)"', _get(admin_client, "/schedule", **params))

    def plans(**params: str) -> list[str]:
        return re.findall(r'data-plan="([^"]+)"', _get(admin_client, "/schedule/plans", **params))

    for shown in (slots, plans):
        assert set(shown()) == {kids, adults}
        assert shown(coach=seed.coach.id) == [adults]
        assert shown(discipline=sport) == [kids]
        assert shown(mine="1") == [kids]
        assert shown(coach=seed.coach.id, discipline=sport) == []
    # Whoever only takes a training for a colleague is a choice of that week as well.
    _staff(admin_client, db, "helper", "admin")
    helper = db.scalar(select(User.id).where(User.username == "helper"))
    assert helper and f'value="{helper}"' not in _get(admin_client, "/schedule")
    slot = _slot_id(admin_client, kids)
    _change(admin_client, kids, slot, kind="substitute", substitute_user_id=helper)
    assert f'value="{helper}"' in _get(admin_client, "/schedule")
    assert slots(coach=helper) == [kids]
    # The week and the filters stay together.
    later = (MONDAY + timedelta(days=7)).isoformat()
    page = _get(admin_client, "/schedule", coach=seed.coach.id)
    assert f'href="/schedule?week={later}&amp;coach={seed.coach.id}"' in page
    page = _get(admin_client, "/schedule", week=later, coach=seed.coach.id)
    assert f'name="week" value="{later}" data-filter-keep' in page
    assert f'href="/schedule?coach={seed.coach.id}"' in page  # this week

    # Without a plan; a saved plan comes back to the same filters.
    token = page_csrf(admin_client, "/schedule/plans")
    r = admin_client.post(
        f"/schedule/plans/{kids}",
        data={
            "csrf_token": token,
            "week": MONDAY.isoformat(),
            "theme": "Захист",
            "discipline": sport,
            "mine": "1",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    back = f"/schedule/plans?week={MONDAY.isoformat()}&discipline={sport}&mine=1#plan-{kids}"
    assert r.headers["location"] == back
    assert plans(plan="none") == [adults]


# ---- "add to the group" --------------------------------------------------------------------


def _many(db: Session, seed: Seed, home: str, count: int, name: str) -> None:
    for n in range(count):
        db.add(
            Athlete(
                club_id=seed.club.id,
                member_club_id=home,
                last_name=f"{name}{n:03}",
                first_name="Тест",
                birth_date=date(1995, 5, 5),
            )
        )
    db.commit()


def _names(client: TestClient, group: str, q: str) -> str:
    r = client.get(f"{GROUPS}/{group}", params={"q": q}, headers={"HX-Target": "candidates"})
    assert r.status_code == 200, r.text
    assert "<html" not in r.text
    return r.text


def _offered(html: str) -> list[str]:
    return re.findall(r'name="athlete_id" value="([^"]+)"', html)


def test_the_server_searches_whom_to_add_to_a_group(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    home, other = club(admin_client, "Дім"), club(admin_client, "Інший")
    group = _group(admin_client, home, capacity=5)["id"]
    _many(db, seed, home, CANDIDATES + 7, "Учень")
    last = athlete(admin_client, "Яв'янко", home)
    foreign = athlete(admin_client, "Яв'янко", other, first="Чужа")
    inside = athlete(admin_client, "Яв'янко", home, first="Уже")
    _members(admin_client, group, inside)

    page = _get(admin_client, f"{GROUPS}/{group}")
    assert len(_offered(page)) == CANDIDATES and last not in page
    assert f"Показано {CANDIDATES} із {CANDIDATES + 8}" in page
    assert _offered(_names(admin_client, group, "яв\u2019ян")) == [last]
    assert foreign not in _names(admin_client, group, "яв")
    assert "Нікого не знайдено" in _names(admin_client, group, "немає")
    # Without scripts everybody is offered at once.
    everybody = _get(admin_client, f"{GROUPS}/{group}", candidates="all")
    assert len(_offered(everybody)) == CANDIDATES + 8

    # A refused form keeps whoever was ticked, also past the first ones.
    ticked = [last, *_offered(page)[:6]]
    token = page_csrf(admin_client, f"{GROUPS}/{group}")
    refused = admin_client.post(
        f"{GROUPS}/{group}/members", data={"csrf_token": token, "athlete_id": ticked}
    )
    assert refused.status_code == 422
    checked = re.findall(r'name="athlete_id" value="([^"]+)" checked', refused.text)
    assert set(checked) == set(ticked)


def test_whom_to_add_is_for_those_who_change_the_group(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    group = _group(admin_client, home, coach_user_id=seed.coach.id)["id"]
    a = athlete(admin_client, "Свій", home)
    path, asks = f"{GROUPS}/{group}", {"HX-Target": "candidates"}
    set_level(admin_client, seed, "training.group", "read")
    assert coach_client.get(path, params={"q": "свій"}, headers=asks).status_code == 403
    set_level(admin_client, seed, "training.group", "write")
    set_level(admin_client, seed, "athlete.contacts", "none")
    assert _offered(_names(coach_client, group, "свій")) == [a]
    r = admin_client.patch(f"/api/v1/athletes/{a}", json={"phone": "+380501112233"})
    assert r.status_code == 200, r.text
    assert _offered(_names(admin_client, group, "0501112233")) == [a]
    assert _offered(_names(coach_client, group, "0501112233")) == []


# ---- private trainings ---------------------------------------------------------------------


def _private(client: TestClient, athletes: list[str], day: date = TODAY, **over: Any) -> str:
    body = {"held_on": day.isoformat(), "starts_at": "10:00", "athlete_ids": athletes, **over}
    r = client.post(f"/api/v1{PRIVATE}", json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _rows(html: str) -> list[str]:
    return re.findall(r'data-private-row="([^"]+)"', html)


def test_a_coach_the_viewer_may_not_see_is_not_named(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім")
    a = athlete(admin_client, "Свій", home)
    hidden = _private(admin_client, [a], coach_user_id=seed.admin.id)
    shown = _private(admin_client, [a], coach_user_id=seed.coach.id)
    seed.admin.display_name = "Прихований Власник"
    db.merge(seed.admin)
    db.commit()
    _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    for path in (PRIVATE, f"{PRIVATE}/{hidden}", f"/athletes/{a}"):
        assert "Прихований Власник" not in _get(deputy, path), path
    assert "Прихований Власник" in _get(admin_client, PRIVATE)
    api = deputy.get(f"/api/v1{PRIVATE}/{hidden}").json()
    assert api["coach_name"] is None
    # Neither is the account a filter: the answer would tell whose training it is.
    page = _get(deputy, PRIVATE, coach=seed.admin.id)
    assert set(_rows(page)) == {hidden, shown}
    found = deputy.get(f"/api/v1{PRIVATE}", params={"coach_user_id": seed.admin.id}).json()
    assert found == []


def test_private_trainings_by_name_status_coach_and_dates(
    admin_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім")
    one = athlete(admin_client, "Мар'яненко", home)
    two = athlete(admin_client, "Бойко", home)
    held = _private(admin_client, [one, two], status="held")
    planned = _private(admin_client, [two], TODAY + timedelta(days=2), coach_user_id=seed.coach.id)
    far = _private(admin_client, [one], TODAY + timedelta(days=90))
    assert _rows(_get(admin_client, PRIVATE)) == [planned, held]
    # By name among all trainings, by dates also far away.
    page = _get(admin_client, PRIVATE, q="мар\u2019ян")
    assert _rows(page) == [far, held] and "Пошук за весь час" in page
    assert _rows(_get(admin_client, PRIVATE, q="мар'ян", to=TODAY.isoformat())) == [held]
    past = _private(admin_client, [two], TODAY - timedelta(days=500))
    long_ago = (TODAY - timedelta(days=600)).isoformat()
    ago = {"from": long_ago, "to": TODAY.isoformat()}
    assert _rows(_get(admin_client, PRIVATE, **ago)) == [past, held]  # not closed yet: first
    # One end alone leaves the other open; its chip says so.
    page = _get(admin_client, PRIVATE, to=TODAY.isoformat())
    assert _rows(page) == [past, held] and "data-private-period" not in page
    assert _rows(_get(admin_client, PRIVATE, status="planned")) == [planned]
    assert _rows(_get(admin_client, PRIVATE, coach=seed.coach.id)) == [planned]
    until = (TODAY + timedelta(days=100)).isoformat()
    assert _rows(_get(admin_client, PRIVATE, to=until, q="мар'ян", status="planned")) == [far]
    nobody = _get(admin_client, PRIVATE, q="немає")
    assert 'mt-2" href="/private-trainings" data-filter-reset' in nobody


def test_private_trainings_have_pages_and_a_coach_sees_their_own(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    a = athlete(admin_client, "Учень", home)
    for n in range(21):
        _private(admin_client, [a], starts_at=f"{n:02}:00")
    page = _get(admin_client, PRIVATE, q="учень", status="planned")
    assert len(_rows(page)) == 20 and _found(page) == 21
    assert "&amp;status=planned&amp;page=2" in page
    assert len(_rows(_get(admin_client, PRIVATE, q="учень", page="2"))) == 1
    own = _private(admin_client, [a], coach_user_id=seed.coach.id)
    set_level(admin_client, seed, "private_training", "read")
    page = _get(coach_client, PRIVATE, coach=seed.admin.id)
    assert _rows(page) == [own] and not _offers(page, "coach")
