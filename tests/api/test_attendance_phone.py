"""«Відвідуваність»: its tabs, the trainings of a day and the search box of a long sheet."""

from __future__ import annotations

import re
from datetime import timedelta

from fastapi.testclient import TestClient

from app.modules.attendance.marking import name_key
from tests.api.conftest_b import athlete, club, disable_module, nav_hrefs
from tests.api.test_admin import set_level
from tests.api.test_groups import TODAY, _group, _members, _slot
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed

PAST = TODAY - timedelta(days=3)


def _shortcuts(page: str) -> list[str]:
    return [h.replace("&amp;", "&") for h in re.findall(r'href="([^"]+)" data-training=', page)]


def test_a_day_lists_its_trainings_and_each_opens_its_sheet(
    admin_client: TestClient, seed: Seed
) -> None:
    south = club(admin_client, "Південь")
    a = athlete(admin_client, "Ранковий", south)
    b = athlete(admin_client, "Вечірній", south)
    day_page = f"/attendance/day?date={PAST.isoformat()}"
    # No schedule yet: the list without a group stands open.
    assert "data-by-club open" in admin_client.get(day_page).text

    morning = _group(admin_client, south, "Ранкова")
    evening = _group(admin_client, south, "Вечірня")
    since = {"started_on": (PAST - timedelta(days=14)).isoformat()}
    _members(admin_client, morning["id"], a)
    _members(admin_client, evening["id"], a, b)
    for g, start, end in ((morning, "08:00", "09:00"), (evening, "19:00", "20:30")):
        _slot(admin_client, g["id"], weekday=PAST.isoweekday(), start=start, end=end, **since)

    page = admin_client.get(day_page).text
    links = _shortcuts(page)
    assert len(links) == 2 and "data-by-club open" not in page
    assert page.index("08:00") < page.index("19:00")  # in the order of the day
    assert page.count("badge-warning") == 2  # a past training nobody has marked
    # The member of a group from today on is not on a sheet of the past: the training is.
    sheet = admin_client.get(links[1])
    assert sheet.status_code == 200 and "Вечірня" in sheet.text
    assert f"{day_page}" in sheet.text  # the way back
    # A training of today has one sheet: the address of old leads to it.
    _slot(admin_client, evening["id"], start="19:00", end="20:30")
    old = f"/attendance?source=group:{evening['id']}&date={TODAY.isoformat()}&time=19:00"
    r = admin_client.get(old, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/today/training?")
    assert admin_client.get(old).text.count("data-row data-status") == 2

    # The athletes of the whole member club, without a group.
    whole = admin_client.get(f"/attendance?club={south}&date={PAST.isoformat()}").text
    assert whole.count("data-row data-status") == 2
    empty = admin_client.get(f"/attendance/day?date={(PAST - timedelta(days=1)).isoformat()}").text
    assert "data-day-empty" in empty and "data-trainings" not in empty
    disable_module(admin_client, "groups")
    assert "data-trainings" not in admin_client.get(day_page).text


def test_the_tabs_and_where_the_menu_leads(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    south = club(admin_client, "Південь", [seed.coach.id])
    _slot(admin_client, _group(admin_client, south)["id"])
    for resource, level in (("attendance", "write"), ("training.group", "read")):
        assert set_level(admin_client, seed, resource, level) == 204

    def lands(client: TestClient) -> tuple[str, list[str]]:
        r = client.get("/attendance")
        assert r.status_code == 200
        return r.url.path, re.findall(r'data-attendance-tab="(\w+)"', r.text)

    def menu(client: TestClient) -> set[str]:
        nav = nav_hrefs(client)
        return {h for h in ("/today", "/attendance") if f'href="{h}"' in nav}

    every = ["today", "day", "journal"]
    assert lands(coach_client) == ("/today", every) == lands(admin_client)
    # One entry in the menu.
    assert menu(coach_client) == {"/attendance"} == menu(admin_client)
    # «Сьогодні» hidden from the coach: the tab goes, the rest stays.
    ui_set(admin_client, "nav:/today", False, seed.coach.id)
    assert lands(coach_client) == ("/attendance/day", ["day", "journal"])
    assert f'value="{TODAY.isoformat()}"' in coach_client.get("/attendance").text
    ui_set(admin_client, "nav:/today", None, seed.coach.id)
    # «Відвідуваність» hidden: «Сьогодні» is an entry and a page of its own.
    ui_set(admin_client, "nav:/attendance", False, seed.coach.id)
    assert menu(coach_client) == {"/today"}
    alone = coach_client.get("/today").text
    assert "data-attendance-tab" not in alone and "/attendance/day" not in alone
    assert coach_client.get("/attendance/day").status_code == 404
    ui_set(admin_client, "nav:/attendance", None, seed.coach.id)
    # The module «Сьогодні» switched off: marking works by itself.
    disable_module(admin_client, "today")
    assert lands(coach_client) == ("/attendance/day", ["day", "journal"])
    today = _shortcuts(coach_client.get("/attendance").text)
    assert len(today) == 1 and coach_client.get(today[0]).url.path == "/attendance"


def test_a_coach_gets_the_trainings_the_coach_may_see(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    south = club(admin_client, "Південь", [seed.coach.id])
    north = club(admin_client, "Північ")
    mine = _group(admin_client, south, "Своя", coach_user_id=seed.coach.id)
    foreign = _group(admin_client, north, "Чужа")
    other = _group(admin_client, south, "Колеги")
    when = {
        "weekday": PAST.isoweekday(),
        "started_on": (PAST - timedelta(days=14)).isoformat(),
    }
    for g, start in ((mine, "18:00"), (foreign, "18:00"), (other, "06:00")):
        _slot(admin_client, g["id"], start=start, end="21:00", **when)
    assert set_level(admin_client, seed, "attendance", "write") == 204
    url = f"/attendance/day?date={PAST.isoformat()}"

    # Without the right to see groups there are no trainings (the club's list remains).
    page = coach_client.get(url)
    assert page.status_code == 200 and "data-trainings" not in page.text
    assert "data-by-club" in page.text
    assert set_level(admin_client, seed, "training.group", "read") == 204
    page = coach_client.get(url).text
    # The coach's own first: a colleague's training can be covered.
    assert len(_shortcuts(page)) == 2 and "Чужа" not in page
    assert page.index("Своя") < page.index("Колеги")
    # A training of a member club that is not the coach's: back to the day.
    r = coach_client.get(
        f"/attendance?source=group:{foreign['id']}&date={PAST.isoformat()}&time=18:00",
        follow_redirects=False,
    )
    assert (r.status_code, r.headers["location"]) == (303, url)
    # The schedule hidden from the coach hides its trainings too.
    ui_set(admin_client, "nav:/schedule", False, seed.coach.id)
    assert "data-trainings" not in coach_client.get(url).text


def test_a_long_list_gets_a_search_box(admin_client: TestClient) -> None:
    south = club(admin_client, "Південь")
    for n in range(10):
        athlete(admin_client, f"Спортсмен{n:02d}", south)
    page = admin_client.get(f"/attendance?club={south}").text
    assert page.count("data-row data-status") == 10 and "data-sheet-filter" not in page
    athlete(admin_client, "Одинадцятий", south, first="Іван")
    page = admin_client.get(f"/attendance?club={south}").text
    assert "data-sheet-filter" in page
    assert 'data-name="одинадцятий іван"' in page  # what the box searches in
    # Apostrophes are folded to the plain one, as the box folds what is typed.
    athlete(admin_client, "Дем\u2019яненко", south, first="Мар\u02bcяна")
    page = admin_client.get(f"/attendance?club={south}").text
    assert 'data-name="дем&#39;яненко мар&#39;яна"' in page
    assert name_key("  ІВАН   Дем`ян ") == "іван дем'ян"
