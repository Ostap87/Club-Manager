"""The marking page as a phone needs it: the day's trainings as shortcuts, a sheet with
a search box, a save bar that stays in sight."""

from __future__ import annotations

import re
from datetime import timedelta

from fastapi.testclient import TestClient

from app.modules.attendance.router import name_key
from tests.api.conftest_b import athlete, club, disable_module
from tests.api.test_admin import set_level
from tests.api.test_groups import TODAY, WEEKDAY, _group, _members, _slot
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed


def _shortcuts(page: str) -> list[str]:
    return [h.replace("&amp;", "&") for h in re.findall(r'href="([^"]+)" data-training', page)]


def test_the_days_trainings_open_their_sheets(admin_client: TestClient, seed: Seed) -> None:
    south = club(admin_client, "Південь")
    a = athlete(admin_client, "Ранковий", south)
    b = athlete(admin_client, "Вечірній", south)
    assert "data-trainings" not in admin_client.get("/attendance").text  # no schedule yet

    morning = _group(admin_client, south, "Ранкова", color="amber")
    evening = _group(admin_client, south, "Вечірня")
    _members(admin_client, morning["id"], a)
    _members(admin_client, evening["id"], a, b)
    _slot(admin_client, morning["id"], start="08:00", end="09:00", place="Зал 1")
    _slot(admin_client, evening["id"], start="19:00", end="20:30")
    _slot(admin_client, evening["id"], weekday=WEEKDAY % 7 + 1, start="10:00", end="11:00")

    page = admin_client.get("/attendance").text
    links = _shortcuts(page)
    assert len(links) == 2 and "data-trainings" in page
    assert page.index("08:00") < page.index("19:00")  # in the order of the day
    assert "Ранкова" in page and "Зал 1" in page and "chip-amber" in page
    # A shortcut is the sheet of that group at that time.
    sheet = admin_client.get(links[1])
    assert sheet.status_code == 200 and sheet.text.count("<li data-row") == 2
    assert "data-trainings" not in sheet.text  # the sheet is chosen: no list above it
    assert 'data-fold-narrow="1"' in sheet.text and "data-pick-summary" in sheet.text
    assert "data-save-bar" in sheet.text and "Вечірня" in sheet.text
    assert sheet.text.count("data-sheet-count") == 1  # the save bar counts, not twice

    # Once marked, the shortcut says how many came.
    marks = {f"mark.{a}": "present", f"mark.{b}": "absent"}
    form = {
        "member_club_id": south,
        "held_on": TODAY.isoformat(),
        "start_time": "19:00",
        "source": f"group:{evening['id']}",
        **marks,
    }
    r = admin_client.post("/attendance", data=form, follow_redirects=False)
    assert r.status_code == 303, r.text
    page = admin_client.get("/attendance").text
    assert "1 / 2" in page and len(_shortcuts(page)) == 2

    # Another day has its own trainings; a day without any has no list.
    tomorrow_like = (TODAY - timedelta(days=6)).isoformat()  # the weekday after today's
    other = admin_client.get(f"/attendance?date={tomorrow_like}").text
    assert len(_shortcuts(other)) == 1 and "10:00" in other
    empty = admin_client.get(f"/attendance?date={(TODAY - timedelta(days=5)).isoformat()}").text
    assert "data-trainings" not in empty

    # The whole-club sheet still opens by hand, with the shortcuts folded above it.
    whole = admin_client.get(f"/attendance?club={south}").text
    assert whole.count("<li data-row") == 2 and len(_shortcuts(whole)) == 2
    assert 'data-fold-narrow="1" data-trainings' in whole
    # The only member club is chosen by itself: the trainings stay open above its sheet,
    # also after somebody recorded the whole-club sheet of that day.
    landing = admin_client.get("/attendance").text
    assert 'data-fold-narrow="" data-trainings' in landing and "<li data-row" in landing
    whole_club = {"member_club_id": south, "held_on": TODAY.isoformat(), **marks}
    r = admin_client.post("/attendance", data=whole_club, follow_redirects=False)
    assert r.status_code == 303, r.text
    assert len(_shortcuts(admin_client.get("/attendance").text)) == 2
    # A session opened by its id is its own page: no shortcuts above it.
    session_id = r.headers["location"].rsplit("=", 1)[-1]
    assert "data-trainings" not in admin_client.get(f"/attendance?session={session_id}").text

    disable_module(admin_client, "groups")
    assert "data-trainings" not in admin_client.get("/attendance").text


def test_a_coach_gets_the_trainings_the_coach_may_see(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    south = club(admin_client, "Південь", [seed.coach.id])
    north = club(admin_client, "Північ")
    mine = _group(admin_client, south, "Своя")
    foreign = _group(admin_client, north, "Чужа")
    for g in (mine, foreign):
        _members(admin_client, g["id"], athlete(admin_client, g["name"], g["member_club_id"]))
        _slot(admin_client, g["id"])
    assert set_level(admin_client, seed, "attendance", "write") == 204

    # Without the right to see groups there are no shortcuts (the club sheet remains).
    page = coach_client.get("/attendance")
    assert page.status_code == 200 and "data-trainings" not in page.text
    assert set_level(admin_client, seed, "training.group", "read") == 204
    page = coach_client.get("/attendance").text
    assert len(_shortcuts(page)) == 1 and "Своя" in page and "Чужа" not in page
    # Every group the coach may see is offered, the coach's own first: a colleague's
    # training can be covered.
    other = _group(admin_client, south, "Колеги")
    _slot(admin_client, other["id"], start="06:00", end="07:00")
    _slot(admin_client, mine["id"], start="20:00", end="21:00")
    r = admin_client.patch(f"/api/v1/groups/{mine['id']}", json={"coach_user_id": seed.coach.id})
    assert r.status_code == 200, r.text
    page = coach_client.get("/attendance").text
    assert len(_shortcuts(page)) == 3
    assert page.index("18:00") < page.index("20:00") < page.index("06:00")
    # Read-only attendance: the shortcut leads nowhere to mark, so it is not offered
    # until the training is recorded.
    assert set_level(admin_client, seed, "attendance", "read") == 204
    assert "data-trainings" not in coach_client.get("/attendance").text
    # Before the club's training is recorded a reader sees no made-up marks...
    sheet = coach_client.get(f"/attendance?club={south}").text
    assert "data-sheet-unmarked" in sheet and "data-sheet-count" not in sheet
    # ...and once it is, the status in words on a phone (there is no button to show it).
    recorded = {"member_club_id": south, "held_on": TODAY.isoformat(), "marks": []}
    assert admin_client.post("/api/v1/attendance/sessions", json=recorded).status_code == 201
    sheet = coach_client.get(f"/attendance?club={south}").text
    assert "data-save-bar" not in sheet and '<span class="badge"' in sheet
    assert '<span class="badge max-sm:hidden"' not in sheet
    assert sheet.count("data-sheet-count") == 1  # without the save bar the head counts
    # The schedule hidden from the coach hides its shortcuts too.
    assert set_level(admin_client, seed, "attendance", "write") == 204
    ui_set(admin_client, "nav:/schedule", False, seed.coach.id)
    assert "data-trainings" not in coach_client.get("/attendance").text


def test_a_long_list_gets_a_search_box(admin_client: TestClient) -> None:
    south = club(admin_client, "Південь")
    for n in range(10):
        athlete(admin_client, f"Спортсмен{n:02d}", south)
    page = admin_client.get(f"/attendance?club={south}").text
    assert page.count("<li data-row") == 10 and "data-sheet-filter" not in page
    athlete(admin_client, "Одинадцятий", south, first="Іван")
    page = admin_client.get(f"/attendance?club={south}").text
    assert "data-sheet-filter" in page
    assert 'data-name="одинадцятий іван"' in page  # what the box searches in
    # Apostrophes are folded to the plain one, as the box folds what is typed.
    athlete(admin_client, "Дем\u2019яненко", south, first="Мар\u02bcяна")
    page = admin_client.get(f"/attendance?club={south}").text
    assert 'data-name="дем&#39;яненко мар&#39;яна"' in page
    assert name_key("  ІВАН   Дем`ян ") == "іван дем'ян"
    # Nothing is chosen (with two member clubs none is picked by itself): the choice is
    # a plain form, not a folded line.
    club(admin_client, "Північ")
    blank = admin_client.get("/attendance").text
    assert "data-pick-summary" not in blank and 'name="club"' in blank
