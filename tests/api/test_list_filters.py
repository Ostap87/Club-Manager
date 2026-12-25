"""The filters of people in the lists of athletes and of memberships: every one of them
finds whom it says, only for a viewer with the right to its data, only when there is
something to choose, and as quickly for a thousand athletes as for ten."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from html import unescape
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.models import Role
from app.modules.athletes import queries
from app.modules.athletes.models import Athlete
from app.modules.athletes.service import rebuild_search
from app.modules.attendance.models import AttendanceMark, AttendanceSession
from app.modules.groups.models import TrainingGroup, TrainingGroupMember
from app.modules.insurance.models import InsurancePolicy
from app.modules.medical.models import MedicalCertificate
from app.modules.membership.models import Membership, MembershipPlan, Payment
from app.modules.portal.models import PortalLink
from tests.api.conftest_b import club, disable_module, set_level
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed, add_user, club_day

TODAY = club_day()


def _person(db: Session, seed: Seed, last: str, **values: Any) -> Athlete:
    a = Athlete(
        club_id=seed.club.id,
        last_name=last,
        **{"first_name": "Тест", "birth_date": date(1995, 5, 5), **values},
    )
    rebuild_search(a)
    db.add(a)
    db.flush()
    return a


def _names(client: TestClient, url: str) -> list[str]:
    """The surnames of the found, in the order of the page."""
    r = client.get(url)
    assert r.status_code == 200, r.text[:300]
    results = r.text[r.text.index('id="results"') :]
    seen = re.findall(r'href="/athletes/\w{26}"[^>]*>(.*?)</a>', results, re.S)
    words = [re.sub(r"<[^>]+>", " ", s).split() for s in seen]
    known = [w for ws in words for w in ws if w.startswith("Т-")]
    return list(dict.fromkeys(known))


def _fields(client: TestClient, url: str) -> set[str]:
    return set(re.findall(r'data-filter-group="([^"]+)"', client.get(url).text))


# ---- the search line ----------------------------------------------------------------------


def test_the_search_line_takes_a_name_as_it_is_typed(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _person(db, seed, "Т-Ґудзь", first_name="Мар’яна", patronymic="Юріївна", phone="+380671112233")
    _person(db, seed, "Т-Іншак", birth_date=date(2012, 3, 5))
    db.commit()
    for q in (
        "мар'яна",
        "МАРʼЯНА гудзь",
        "юріївна мар",
        "Ґудзь Маряна Юріївна",
        "067 111 22 33",
        "1112233",
        "067.111\u00a022\u201133",
    ):
        assert _names(admin_client, f"/athletes?view=table&q={q}") == ["Т-Ґудзь"], q
    for q in ("05.03.2012", "03.2012", "2012"):
        assert _names(admin_client, f"/athletes?view=table&q={q}") == ["Т-Іншак"], q
    # Only signs that a name is compared without: nobody, not everybody.
    assert _names(admin_client, "/athletes?view=table&q='") == []


def test_names_are_in_the_order_of_the_alphabet(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    order = ["Т-Абрамів", "Т-Ґалаґан", "Т-Єсенчук", "Т-Івась", "Т-Їжак", "Т-Яценко"]
    for last in reversed(order):
        _person(db, seed, last)
    db.commit()
    assert _names(admin_client, "/athletes?view=table") == order


# ---- the person ---------------------------------------------------------------------------


def _years_ago(years: int, shift: int = 0) -> date:
    return queries.years_ago(TODAY, years) + timedelta(days=shift)


def test_age_birth_date_birthday_and_sex(admin_client: TestClient, db: Session, seed: Seed) -> None:
    _person(db, seed, "Т-Рівно", birth_date=_years_ago(10), sex="female")
    _person(db, seed, "Т-Завтра", birth_date=_years_ago(10, 1), sex="male")
    _person(db, seed, "Т-Старший", birth_date=_years_ago(40, 100))
    db.commit()
    url = "/athletes?view=table&"
    # Ten full years today; tomorrow's birthday is still nine.
    assert _names(admin_client, url + "f.years.min=10") == ["Т-Рівно", "Т-Старший"]
    assert _names(admin_client, url + "f.years.max=9") == ["Т-Завтра"]
    assert _names(admin_client, url + "f.years.min=10&f.years.max=10") == ["Т-Рівно"]
    assert _names(admin_client, url + "f.years.min=39&f.years.max=12") == ["Т-Старший"]
    born = _years_ago(10).isoformat()
    assert _names(admin_client, f"{url}f.born.min={born}&f.born.max={born}") == ["Т-Рівно"]
    assert _names(admin_client, url + "f.birthday=today") == ["Т-Рівно"]
    assert _names(admin_client, url + "f.birthday=week") == ["Т-Завтра", "Т-Рівно"]
    assert _names(admin_client, url + "f.sex=female") == ["Т-Рівно"]
    # Nonsense filters nothing and shows no chip.
    page = admin_client.get("/athletes?f.years.min=nan&f.born.min=2012-99-01&f.birthday=x").text
    assert "data-filter-chips" not in page


@pytest.mark.parametrize("when", queries.BIRTHDAYS)
@pytest.mark.parametrize("today", [date(2026, 12, 28), date(2027, 2, 28), date(2028, 2, 29)])
def test_whose_birthday_is_when(db: Session, seed: Seed, when: str, today: date) -> None:
    """Against a plain count over the calendar, the turn of the year and 29 February
    included."""
    born = {
        _person(db, seed, f"Т-{n}", birth_date=d).id: d
        for n, d in enumerate(
            date(2000, 1, 1) + timedelta(days=x) for x in (0, 2, 3, 31, 57, 58, 59, 60, 361, 362)
        )
    }

    def in_year(d: date, year: int) -> date:
        try:
            return d.replace(year=year)
        except ValueError:
            return date(year, 2, 28)

    def due(d: date) -> bool:
        if when in ("today", "week"):
            days = [today + timedelta(days=n) for n in range(1 if when == "today" else 7)]
            return any(in_year(d, x.year) == x for x in days)
        month = today.month if when == "month" else today.month % 12 + 1
        return d.month == month

    found = set(db.scalars(select(Athlete.id).where(queries.birthday(when, today))))
    assert found == {i for i, d in born.items() if due(d)}


# ---- the modules --------------------------------------------------------------------------


def _groups(db: Session, seed: Seed, club_id: str) -> tuple[TrainingGroup, TrainingGroup]:
    made = [
        TrainingGroup(club_id=seed.club.id, member_club_id=club_id, name=n, coach_user_id=c)
        for n, c in (("Ранкова", seed.coach.id), ("Вечірня", None))
    ]
    db.add_all(made)
    db.flush()
    return made[0], made[1]


def _joins(db: Session, a: Athlete, g: TrainingGroup, left: date | None = None) -> None:
    joined = TODAY - timedelta(days=30)
    db.add(
        TrainingGroupMember(
            club_id=a.club_id, group_id=g.id, athlete_id=a.id, joined_on=joined, left_on=left
        )
    )


def test_group_coach_and_cabinet(admin_client: TestClient, db: Session, seed: Seed) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    morning, evening = _groups(db, seed, home)
    a, b, c = (_person(db, seed, f"Т-{x}", member_club_id=home) for x in ("Аб", "Бе", "Ве"))
    _joins(db, a, morning)
    _joins(db, b, evening)
    _joins(db, c, morning, left=TODAY)  # left: no longer of the group
    user = add_user(db, seed.club, "cabinet", "Парольчик-Лелека-7", Role.ATHLETE)
    db.add(PortalLink(club_id=seed.club.id, user_id=user.id, athlete_id=b.id))
    db.commit()
    url = "/athletes?view=table&"
    assert _names(admin_client, f"{url}f.group={morning.id}") == ["Т-Аб"]
    assert _names(admin_client, f"{url}f.group={morning.id}&f.group={evening.id}") == [
        "Т-Аб",
        "Т-Бе",
    ]
    assert _names(admin_client, url + "f.group=none") == ["Т-Ве"]
    assert _names(admin_client, f"{url}f.coach={seed.coach.id}") == ["Т-Аб"]
    assert _names(admin_client, url + "f.cabinet=yes") == ["Т-Бе"]
    assert _names(admin_client, url + "f.cabinet=no") == ["Т-Аб", "Т-Ве"]


def _papers(db: Session, a: Athlete, days: int) -> None:
    until = TODAY + timedelta(days=days)
    start = TODAY - timedelta(days=300)
    common = {"club_id": a.club_id, "athlete_id": a.id, "valid_until": until}
    db.add(MedicalCertificate(issued_on=start, **common))
    db.add(InsurancePolicy(provider="Поліс", policy_number="1", valid_from=start, **common))


def _membership(
    db: Session, a: Athlete, plan: MembershipPlan, days: int, paid: int = 1000
) -> Membership:
    m = Membership(
        club_id=a.club_id,
        athlete_id=a.id,
        plan_id=plan.id,
        start_date=TODAY - timedelta(days=60),
        end_date=TODAY + timedelta(days=days),
        price=1000,
        base_price=1000,
    )
    db.add(m)
    db.flush()
    if paid:
        db.add(
            Payment(
                club_id=a.club_id, membership_id=m.id, athlete_id=a.id, paid_on=TODAY, amount=paid
            )
        )
    return m


def _plan(db: Session, seed: Seed, name: str = "Місячний") -> MembershipPlan:
    plan = MembershipPlan(club_id=seed.club.id, name=name, price=1000, duration_months=1)
    db.add(plan)
    db.flush()
    return plan


def test_a_filter_with_nothing_to_choose_is_not_shown(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = _person(db, seed, "Т-Аб")
    db.commit()
    bare = _fields(admin_client, "/athletes")
    assert {"discipline", "status", "f-years", "f-born", "f-birthday"} <= bare
    empty = {"f-group", "f-coach", "f-membership_state", "f-owes", "f-sex", "f-medical_status"}
    empty |= {"f-insurance", "f-attendance_no_visits", "f-cabinet"}
    assert not bare & empty
    home = club(admin_client, "Дім", [seed.coach.id])
    _joins(db, a, _groups(db, seed, home)[0])
    a.sex = "male"
    _papers(db, a, 100)
    _membership(db, a, _plan(db, seed), 100)
    sheet = AttendanceSession(club_id=seed.club.id, member_club_id=home, held_on=TODAY)
    db.add(sheet)
    db.flush()
    db.add(AttendanceMark(club_id=seed.club.id, session_id=sheet.id, athlete_id=a.id))
    user = add_user(db, seed.club, "cabinet", "Парольчик-Лелека-7", Role.ATHLETE)
    db.add(PortalLink(club_id=seed.club.id, user_id=user.id, athlete_id=a.id))
    db.commit()
    assert empty <= _fields(admin_client, "/athletes")


def test_the_choices_say_nothing_of_a_foreign_club(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    own, foreign = club(admin_client, "Свій", [seed.coach.id]), club(admin_client, "Чужий")
    _person(db, seed, "Т-Свій", member_club_id=own)
    other = _person(db, seed, "Т-Чужий", member_club_id=foreign, sex="male")
    _papers(db, other, 100)
    _membership(db, other, _plan(db, seed), 100)
    db.commit()
    for resource in ("athlete.core", "membership", "membership.payment", "medical", "insurance"):
        set_level(admin_client, seed, resource, "read")
    offered = {"f-sex", "f-medical_status", "f-insurance", "f-membership_state", "f-owes"}
    assert offered <= _fields(admin_client, "/athletes")
    assert not offered & _fields(coach_client, "/athletes")


def test_a_birth_date_is_not_searched_without_its_right(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The search of a page that shows names alone (messages, teams) tells no birth date."""
    a = _person(db, seed, "Т-Іншак", birth_date=date(2012, 3, 5))
    for births, found in ((False, []), (True, [a.id])):
        assert list(
            db.scalars(select(Athlete.id).where(queries.search("2012", births=births)))
        ) == (found)


def test_telegram_finds_a_person_by_the_same_words(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _person(db, seed, "Ґудзь-Іваненко", first_name="Мар’яна")
    db.commit()
    for q in ("мар'яна", "Ґудзь", "іваненко гудзь"):
        page = admin_client.get("/telegram/people", params={"q": q})
        assert page.status_code == 200 and "Ґудзь-Іваненко" in page.text, q


def test_a_name_with_a_birth_date(admin_client: TestClient, db: Session, seed: Seed) -> None:
    _person(db, seed, "Т-Бойко", birth_date=date(2005, 3, 12))
    _person(db, seed, "Т-Бойко-Старша", birth_date=date(1999, 3, 12))
    db.commit()
    for q in ("бойко 2005", "2005 бойко", "бойко 12.03.2005", "2005-03-12", "03.2005 т-бойко"):
        page = admin_client.get("/athletes", params={"view": "table", "q": q}).text
        assert "Т-Бойко" in page and "Т-Бойко-Старша" not in page, q


def test_every_label_and_number_is_whole(
    admin_client: TestClient, db: Session, seed: Seed, caplog: pytest.LogCaptureFixture
) -> None:
    a = _person(db, seed, "Т-Мітка", current_weight_kg=70)
    _papers(db, a, 100)
    db.commit()
    for url in ("/athletes", "/membership?tab=all", "/reports?ds=athletes&f.years.min=40"):
        assert admin_client.get(url).status_code == 200
    assert "Missing translation key" not in caplog.text
    report = admin_client.get("/reports?ds=athletes&f.years.min=40").text
    assert 'value="40"' in report and 'value="40.0"' not in report
    # A chip says what the list really did.
    heavy = admin_client.get("/athletes?view=table&wmin=50000").text
    assert "50000" in heavy and "Т-Мітка" not in heavy
    odd = "/reports?ds=athletes&f.attendance_no_visits=99999999999999999999"
    assert admin_client.get(odd).status_code == 200
    assert admin_client.get("/api/v1/athletes?page=99999999999999999999").status_code == 422


def test_the_ends_of_the_weight_change_places(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _person(db, seed, "Т-Аб", current_weight_kg=70)
    db.commit()
    assert _names(admin_client, "/athletes?view=table&wmin=90&wmax=60") == ["Т-Аб"]
    # An age group that is gone finds nobody and says so.
    gone = admin_client.get("/athletes?age=gone").text
    assert 'data-empty="filtered"' in gone


def test_filters_follow_the_rights_and_the_interface_settings(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    a = _person(db, seed, "Т-Аб", member_club_id=home)
    _membership(db, a, _plan(db, seed), 100, paid=0)
    _papers(db, a, 100)
    db.commit()
    set_level(admin_client, seed, "athlete.core", "read")
    for resource in ("membership", "membership.payment", "medical", "insurance"):
        set_level(admin_client, seed, resource, "read")
    closed = {
        "membership.payment": ("f-owes", "f.owes=no"),
        "membership": ("f-membership_state", "f.membership_state=expired"),
    }
    for resource, (field, query) in closed.items():
        assert field in _fields(coach_client, "/athletes"), field
        assert _names(coach_client, f"/athletes?view=table&{query}") == []
        set_level(admin_client, seed, resource, "none")
        # Without the right: no control, no chip and no effect that would tell the answer.
        assert field not in _fields(coach_client, "/athletes")
        assert _names(coach_client, f"/athletes?view=table&{query}") == ["Т-Аб"]
        assert "data-filter-chips" not in coach_client.get(f"/athletes?{query}").text
    # A payment is a part of its membership: who owes is not told without the membership,
    # nor to whom the administrator hid the debtors.
    set_level(admin_client, seed, "membership.payment", "read")
    assert "f-owes" not in _fields(coach_client, "/athletes")
    assert _names(coach_client, "/athletes?view=table&f.owes=no") == ["Т-Аб"]
    set_level(admin_client, seed, "membership", "read")
    assert "f-owes" in _fields(coach_client, "/athletes")
    ui_set(admin_client, "ui:membership.tab.debtors", False, seed.coach.id)
    assert "f-owes" not in _fields(coach_client, "/athletes")
    assert _names(coach_client, "/athletes?view=table&f.owes=no") == ["Т-Аб"]
    # Hidden in the settings of the interface, for coaches only.
    ui_set(admin_client, "ui:athletes.filter.birthday", False)
    assert "f-birthday" not in _fields(coach_client, "/athletes")
    assert "f-birthday" in _fields(admin_client, "/athletes")
    # A module that is off takes its filters away.
    disable_module(admin_client, "membership")
    assert "f-membership_state" not in _fields(admin_client, "/athletes")


def test_a_coach_finds_nobody_of_a_foreign_club(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    own, foreign = club(admin_client, "Свій", [seed.coach.id]), club(admin_client, "Чужий")
    group, _ = _groups(db, seed, foreign)
    mine = _person(db, seed, "Т-Свій", member_club_id=own)
    other = _person(db, seed, "Т-Чужий", member_club_id=foreign)
    _joins(db, other, group)
    plan = _plan(db, seed)
    for a in (mine, other):
        _membership(db, a, plan, 100, paid=0)
    db.commit()
    for resource in ("athlete.core", "membership", "membership.payment", "groups"):
        set_level(admin_client, seed, resource, "read")
    for page in ("/athletes?view=table", "/membership?tab=all"):
        assert _names(coach_client, page) == ["Т-Свій"]
        assert "Т-Чужий" not in coach_client.get(f"{page}&f.group={group.id}").text
        assert "Т-Чужий" not in coach_client.get(f"{page}&club={foreign}").text
        assert "Т-Чужий" not in coach_client.get(f"{page}&q=чужий").text.split('id="results"')[1]
        assert "Ранкова" not in coach_client.get(page).text


def test_the_file_has_what_the_list_shows(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _person(db, seed, "Т-Юний", birth_date=_years_ago(10))
    _person(db, seed, "Т-Дорослий", birth_date=_years_ago(30))
    db.commit()
    file = admin_client.get("/athletes/export.csv?f.years.max=17").content.decode("utf-8-sig")
    assert "Т-Юний" in file and "Т-Дорослий" not in file
    page = admin_client.get("/athletes?f.years.max=17").text
    link = re.search(r'id="export-link"[^>]*href="([^"]+)"', page)
    assert link is not None and "f.years.max=17" in unescape(link.group(1))


# ---- the memberships ----------------------------------------------------------------------


@pytest.fixture
def money(admin_client: TestClient, db: Session, seed: Seed) -> dict[str, str]:
    """Three people: a child who owes, a grown-up who paid, one whose membership ended."""
    home, away = club(admin_client, "Дім", [seed.coach.id]), club(admin_client, "Гості")
    month, year = _plan(db, seed), _plan(db, seed, "Річний")
    child = _person(
        db, seed, "Т-Дитина", first_name="Мар’яна", birth_date=_years_ago(9), member_club_id=home
    )
    grown = _person(db, seed, "Т-Доросла", birth_date=_years_ago(33), member_club_id=away)
    ended = _person(db, seed, "Т-Минула", birth_date=_years_ago(20), member_club_id=home)
    _membership(db, child, month, 20, paid=400)
    _membership(db, grown, year, 200)
    _membership(db, ended, month, -10)
    db.commit()
    return {"home": home, "away": away, "month": month.id, "year": year.id}


def test_memberships_by_person_plan_and_day(
    admin_client: TestClient, money: dict[str, str]
) -> None:
    url = "/membership?tab=all&"
    assert _names(admin_client, url + "q=мар'яна") == ["Т-Дитина"]
    assert _names(admin_client, url + "f.years.max=17") == ["Т-Дитина"]
    assert _names(admin_client, url + f"club={money['away']}") == ["Т-Доросла"]
    assert _names(admin_client, url + f"plan={money['year']}") == ["Т-Доросла"]
    assert _names(admin_client, url + "f.owes=yes") == ["Т-Дитина"]
    assert set(_names(admin_client, url + "f.owes=no")) == {"Т-Доросла", "Т-Минула"}
    until = (TODAY + timedelta(days=20)).isoformat()
    assert _names(admin_client, f"{url}ends.min={TODAY.isoformat()}&ends.max={until}") == [
        "Т-Дитина"
    ]
    assert _names(admin_client, "/membership?tab=debtors&f.years.min=18") == []


def test_the_tabs_keep_the_filters(admin_client: TestClient, money: dict[str, str]) -> None:
    page = admin_client.get("/membership?tab=all&f.years.max=17").text
    results = page[page.index('id="results"') :]
    assert 'href="/membership?tab=debtors&amp;f.years.max=17"' in results
    assert "Знайдено: 1" in results and "data-filter-chips" in results
    empty = admin_client.get("/membership?tab=expired&f.years.max=17").text
    assert 'href="/membership?tab=expired" data-filter-reset' in empty


def test_a_viewer_of_memberships_alone_learns_no_birth_dates(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, money: dict[str, str]
) -> None:
    set_level(admin_client, seed, "athlete.core", "none")
    set_level(admin_client, seed, "membership", "read")
    set_level(admin_client, seed, "membership.payment", "none")
    fields = _fields(coach_client, "/membership?tab=all")
    assert fields and not [f for f in fields if f.startswith("f-")]
    year = _years_ago(9).year
    assert _names(coach_client, f"/membership?tab=all&q={year}") == []
    assert _names(coach_client, "/membership?tab=all&q=дитина") == ["Т-Дитина"]
    # A debt asked for by hand changes nothing.
    both = {"Т-Дитина", "Т-Минула"}
    assert set(_names(coach_client, "/membership?tab=all&f.owes=yes")) == both


# ---- a large club -------------------------------------------------------------------------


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


EVERYTHING = "&".join(
    (
        "q=тест",
        "f.years.min=5",
        "f.years.max=90",
        "f.group=none",
        "f.cabinet=no",
        "f.membership_state=active",
        "f.owes=no",
        "f.sex=male",
    )
)


def test_a_thousand_athletes_cost_no_more_queries(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    group, _ = _groups(db, seed, home)
    plan = _plan(db, seed)

    def grow(start: int, stop: int) -> None:
        people = []
        for n in range(start, stop):
            a = Athlete(
                club_id=seed.club.id,
                last_name=f"Т-{n:04d}",
                first_name="Тест",
                birth_date=date(1980 + n % 35, 1 + n % 12, 1 + n % 28),
                sex="male" if n % 2 else "female",
                member_club_id=home,
            )
            rebuild_search(a)
            people.append(a)
        db.add_all(people)
        db.flush()
        session = AttendanceSession(
            club_id=seed.club.id,
            member_club_id=home,
            held_on=TODAY - timedelta(days=start + 1),
        )
        db.add(session)
        db.flush()
        for n, a in enumerate(people):
            if n % 3 == 0:
                _joins(db, a, group)
            _membership(db, a, plan, 50 - n % 60)
            _papers(db, a, 60 - n % 90)
            db.add(AttendanceMark(club_id=a.club_id, session_id=session.id, athlete_id=a.id))
        db.commit()

    # As many as a page shows, then fifty times more.
    pages = ("/athletes", "/athletes?view=table", "/membership?tab=all")
    grow(0, 90)
    counts: dict[str, int] = {}
    for step in ("few", "many"):
        if step == "many":
            grow(90, 1000)
        for page in pages:
            for query in ("", EVERYTHING):
                url = f"{page}{'&' if '?' in page else '?'}{query}"
                admin_client.get(url)
                with _counted() as seen:
                    r = admin_client.get(url)
                assert r.status_code == 200 and "Т-" in r.text.split('id="results"')[1], url
                if step == "few":
                    counts[url] = len(seen)
                else:
                    # The payments and freezes of the memberships are read by 500.
                    assert len(seen) <= counts[url] + 10, (url, len(seen), counts[url])
    assert max(counts.values()) < 90, counts


def test_the_conditions_are_of_both_databases() -> None:
    """PostgreSQL takes them too: compiled for it, with nothing of SQLite alone."""
    stmt = select(Athlete.id).where(
        queries.search("Бойко 067", contacts=True),
        queries.birthday("week", date(2026, 12, 28)),
        queries.aged(5, 17, TODAY),
        queries.born_between(date(2000, 1, 1), None),
    )
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    assert "EXTRACT(month FROM athlete.birth_date)" in sql and "strftime" not in sql
