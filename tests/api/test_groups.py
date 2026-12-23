"""Training groups and the weekly schedule: groups, members and slots, the week view,
the attendance sheet of one group, what a coach may see and change."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import AuditLog, Role
from app.modules.athletes.models import Discipline
from app.modules.groups.models import TrainingGroupMember, TrainingSlot
from app.modules.groups.service import parse_hhmm, slot_summary
from tests.api.conftest_b import athlete, club, disable_module, discipline
from tests.api.test_admin import set_level
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed, add_user, club_day, page_csrf

TODAY = club_day()
WEEKDAY = TODAY.isoweekday()
MONDAY = TODAY - timedelta(days=WEEKDAY - 1)
LAST_WEEK = (MONDAY - timedelta(days=7)).isoformat()


def _me(client: TestClient) -> str:
    """The id of the account the client is signed in with."""
    return str(client.get("/api/v1/auth/me").json()["id"])


def _led(client: TestClient, over: dict[str, Any]) -> dict[str, Any]:
    """A group needs a coach or a responsible person (K1): whoever creates it leads it,
    unless the test names one."""
    if "coach_user_id" in over or "responsible_user_id" in over:
        return over
    return {"coach_user_id": _me(client), **over}


def _group(client: TestClient, member_club: str, name: str = "Діти 7–10", **over: Any) -> dict:
    body = {"name": name, "member_club_id": member_club, **_led(client, over)}
    r = client.post("/api/v1/groups", json=body)
    assert r.status_code == 201, r.text
    return dict(r.json())


def _slot(
    client: TestClient,
    group_id: str,
    weekday: int = WEEKDAY,
    start: str = "18:00",
    end: str = "19:30",
    expect: int = 201,
    **over: Any,
) -> dict:
    # On the schedule since last week, unless the test says otherwise.
    body = {"weekday": weekday, "starts_at": start, "ends_at": end, "started_on": LAST_WEEK}
    r = client.post(f"/api/v1/groups/{group_id}/slots", json={**body, **over})
    assert r.status_code == expect, r.text
    return dict(r.json())


def _members(client: TestClient, group_id: str, *ids: str, expect: int = 200) -> list[str]:
    r = client.post(f"/api/v1/groups/{group_id}/members", json={"athlete_ids": list(ids)})
    assert r.status_code == expect, r.text
    return [m["athlete_id"] for m in r.json()] if expect == 200 else []


def _week(client: TestClient, **params: Any) -> list[dict]:
    r = client.get("/api/v1/schedule", params=params)
    assert r.status_code == 200, r.text
    return list(r.json())


# ---- small pieces ---------------------------------------------------------------------


def test_times_and_the_weekly_summary() -> None:
    assert parse_hhmm("18:00") == "18:00" and parse_hhmm("9:30") == "09:30"
    assert parse_hhmm("18:00:00") == "18:00"
    assert parse_hhmm("25:00") is None and parse_hhmm("18") is None and parse_hhmm("") is None
    slots = [
        TrainingSlot(weekday=5, starts_at="18:00", ends_at="19:30"),
        TrainingSlot(weekday=1, starts_at="18:00", ends_at="19:30"),
        TrainingSlot(weekday=6, starts_at="11:00", ends_at="12:00"),
        TrainingSlot(weekday=3, starts_at="18:00", ends_at="19:30"),
    ]
    assert slot_summary(slots) == [((1, 3, 5), "18:00", "19:30"), ((6,), "11:00", "12:00")]


# ---- groups, members, slots -----------------------------------------------------------


def test_group_with_members_and_slots(admin_client: TestClient, seed: Seed, db: Session) -> None:
    home = club(admin_client, "Північ")
    bjj = discipline(admin_client)
    g = _group(admin_client, home, discipline_id=bjj, coach_user_id=seed.coach.id, color="amber")
    assert g["members"] == 0 and g["slots"] == [] and g["is_active"] is True
    assert g["discipline_id"] == bjj and g["coach_user_id"] == seed.coach.id

    a, b = athlete(admin_client, "Перший", home), athlete(admin_client, "Другий", home)
    assert _members(admin_client, g["id"], a, b) == [b, a]  # by name
    assert _members(admin_client, g["id"], a) == [b, a]  # adding again changes nothing
    _slot(admin_client, g["id"], 1, place="Зал 1")
    _slot(admin_client, g["id"], 3)
    got = admin_client.get(f"/api/v1/groups/{g['id']}").json()
    assert got["members"] == 2
    assert [(s["weekday"], s["starts_at"], s["place"]) for s in got["slots"]] == [
        (1, "18:00", "Зал 1"),
        (3, "18:00", None),
    ]

    # The pages: the list, the group, the athlete's profile.
    html = admin_client.get("/schedule/groups").text
    assert f'data-group="{g["id"]}"' in html and "Пн, Ср 18:00–19:30" in html
    html = admin_client.get(f"/schedule/groups/{g['id']}").text
    assert f'data-member="{a}"' in html and "data-slot-form" in html
    profile = admin_client.get(f"/athletes/{a}").text
    assert "data-profile-groups" in profile and f'href="/schedule/groups/{g["id"]}"' in profile

    # Leaving the group ends the membership; the row stays and the athlete can return.
    assert admin_client.delete(f"/api/v1/groups/{g['id']}/members/{a}").status_code == 204
    assert admin_client.delete(f"/api/v1/groups/{g['id']}/members/{a}").status_code == 404
    left = admin_client.get(f"/api/v1/groups/{g['id']}/members").json()
    assert [m["athlete_id"] for m in left] == [b]
    assert admin_client.get(f"/api/v1/groups/{g['id']}").json()["members"] == 1
    db.expire_all()
    rows = db.scalars(select(TrainingGroupMember).where(TrainingGroupMember.athlete_id == a)).all()
    assert [r.left_on for r in rows] == [TODAY] and rows[0].deleted_at is None
    assert _members(admin_client, g["id"], a) == [b, a]
    # The audit log has the group and the change of its members.
    kinds = set(db.scalars(select(AuditLog.entity_type)).all())
    assert {"training_group", "training_group_member", "training_slot"} <= kinds


def test_validation(admin_client: TestClient, seed: Seed) -> None:
    home, other = club(admin_client, "Північ"), club(admin_client, "Південь")
    g = _group(admin_client, home)

    def bad(body: dict, field: str, url: str = "/api/v1/groups") -> None:
        r = admin_client.post(url, json=body)
        assert r.status_code == 422 and field in r.json()["errors"], r.text

    bad({"name": " ", "member_club_id": home}, "name")
    bad({"name": "x" * 121, "member_club_id": home}, "name")
    bad({"name": "діти 7–10", "member_club_id": home}, "name")  # same name, another case
    bad({"name": "Інша", "member_club_id": "nope"}, "member_club_id")
    bad({"name": "Інша", "member_club_id": home, "discipline_id": "nope"}, "discipline_id")
    bad({"name": "Інша", "member_club_id": home, "coach_user_id": "nope"}, "coach_user_id")
    bad({"name": "Інша", "member_club_id": home, "color": "neon"}, "color")
    _group(admin_client, other)  # the same name is fine in another club

    slots = f"/api/v1/groups/{g['id']}/slots"
    bad({"weekday": 8, "starts_at": "18:00", "ends_at": "19:00"}, "weekday", slots)
    bad({"weekday": 1, "starts_at": "soon", "ends_at": "19:00"}, "starts_at", slots)
    bad({"weekday": 1, "starts_at": "19:00", "ends_at": "18:00"}, "ends_at", slots)
    _slot(admin_client, g["id"], 1)
    bad({"weekday": 1, "starts_at": "18:00", "ends_at": "20:00"}, "starts_at", slots)

    # Only active athletes of the group's own club can join.
    stranger = athlete(admin_client, "Чужий", other)
    _members(admin_client, g["id"], stranger, expect=422)
    _members(admin_client, g["id"], expect=422)
    _members(admin_client, g["id"], "nope", expect=422)


def test_edit_switch_off_and_keep_what_is_not_sent(admin_client: TestClient, seed: Seed) -> None:
    home, other = club(admin_client, "Північ"), club(admin_client, "Південь")
    bjj = discipline(admin_client)
    g = _group(admin_client, home, discipline_id=bjj, coach_user_id=seed.coach.id, note="вечір")
    url = f"/api/v1/groups/{g['id']}"
    r = admin_client.patch(url, json={"name": "Початківці"})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Початківці" and r.json()["discipline_id"] == bjj
    assert r.json()["coach_user_id"] == seed.coach.id and r.json()["note"] == "вечір"
    r = admin_client.patch(url, json={"discipline_id": "", "note": ""})
    assert r.status_code == 200, r.text
    assert (r.json()["discipline_id"], r.json()["note"]) == (None,) * 2
    # The coach is not cleared while the group has no responsible person (K1).
    r = admin_client.patch(url, json={"coach_user_id": None})
    assert r.status_code == 422 and "coach_user_id" in r.json()["errors"]

    # A group with people in it does not move to another club.
    _members(admin_client, g["id"], athlete(admin_client, "Свій", home))
    moved = admin_client.patch(url, json={"member_club_id": other})
    assert moved.status_code == 422 and "member_club_id" in moved.json()["errors"]

    # Switched off: gone from the list and the schedule, still there with ?inactive.
    _slot(admin_client, g["id"])
    assert len(_week(admin_client)) == 1
    assert admin_client.patch(url, json={"is_active": False}).json()["is_active"] is False
    assert admin_client.get("/api/v1/groups").json() == []
    assert [x["id"] for x in admin_client.get("/api/v1/groups?inactive=true").json()] == [g["id"]]
    assert _week(admin_client) == []
    assert f'data-group="{g["id"]}"' not in admin_client.get("/schedule/groups").text
    assert f'data-group="{g["id"]}"' in admin_client.get("/schedule/groups?show=all").text


def test_web_forms(admin_client: TestClient, db: Session) -> None:
    home = club(admin_client, "Північ")
    a = athlete(admin_client, "Перший", home)
    token = page_csrf(admin_client, "/schedule/groups/new")
    form = {
        "csrf_token": token,
        "name": "Дорослі",
        "member_club_id": home,
        "color": "indigo",
        "coach_user_id": _me(admin_client),
    }
    r = admin_client.post("/schedule/groups/new", data=form, follow_redirects=False)
    assert r.status_code == 303, r.text
    url = r.headers["location"]
    gid = url.rsplit("/", 1)[1]
    # A mistake comes back with the form filled in.
    again = admin_client.post("/schedule/groups/new", data=form)
    assert again.status_code == 422 and "вже є група з такою назвою" in again.text

    r = admin_client.post(
        f"{url}/slots",
        data={"csrf_token": token, "weekday": "2", "starts_at": "19:00", "ends_at": "20:30"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    wrong = admin_client.post(
        f"{url}/slots",
        data={"csrf_token": token, "weekday": "2", "starts_at": "21:00", "ends_at": "20:30"},
    )
    assert wrong.status_code == 422 and "Кінець має бути пізніше" in wrong.text
    assert 'value="21:00"' in wrong.text
    r = admin_client.post(
        f"{url}/members", data={"csrf_token": token, "athlete_id": [a]}, follow_redirects=False
    )
    assert r.status_code == 303
    html = admin_client.get(url).text
    assert f'data-member="{a}"' in html and "19:00–20:30" in html

    slot_id = db.scalars(select(TrainingSlot.id)).one()
    r = admin_client.post(
        f"{url}/slots/{slot_id}/remove", data={"csrf_token": token}, follow_redirects=False
    )
    assert r.status_code == 303
    r = admin_client.post(
        f"{url}/members/{a}/remove", data={"csrf_token": token}, follow_redirects=False
    )
    assert r.status_code == 303
    html = admin_client.get(url).text
    assert f'data-member="{a}"' not in html and "19:00–20:30" not in html
    # Edit: the unticked box switches the group off.
    r = admin_client.post(
        f"{url}/edit",
        data={
            "csrf_token": token,
            "name": "Дорослі",
            "member_club_id": home,
            "color": "sky",
            "coach_user_id": _me(admin_client),
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    got = admin_client.get(f"/api/v1/groups/{gid}").json()
    assert got["is_active"] is False and got["color"] == "sky"


# ---- the week -------------------------------------------------------------------------


def test_week_view(admin_client: TestClient) -> None:
    home = club(admin_client, "Північ")
    kids, adults = _group(admin_client, home, "Діти"), _group(admin_client, home, "Дорослі")
    _members(admin_client, kids["id"], athlete(admin_client, "Малий", home))
    _slot(admin_client, kids["id"], 1, "17:00", "18:00")
    _slot(admin_client, adults["id"], 1, "09:00", "10:30")
    _slot(admin_client, adults["id"], 7, "11:00", "12:00")
    cells = _week(admin_client)
    assert [(c["date"], c["starts_at"], c["group_name"], c["members"]) for c in cells] == [
        (MONDAY.isoformat(), "09:00", "Дорослі", 0),
        (MONDAY.isoformat(), "17:00", "Діти", 1),
        ((MONDAY + timedelta(days=6)).isoformat(), "11:00", "Дорослі", 0),
    ]
    assert all(c["session_id"] is None and c["present"] is None for c in cells)
    # Any date of a week gives that week.
    later = _week(admin_client, week=(MONDAY + timedelta(days=10)).isoformat())
    assert later[0]["date"] == (MONDAY + timedelta(days=7)).isoformat()

    html = admin_client.get("/schedule").text
    assert html.count("data-slot=") == 3 and f'data-day="{TODAY.isoformat()}"' in html
    assert 'aria-current="date"' in html
    # The week has no "new group" button of its own: that is on the Groups tab, which the
    # tour points at (audit D19). A day without trainings is an inline empty state.
    assert 'href="/schedule/groups/new"' not in html and 'data-guide="groups-tab"' in html
    assert html.count("data-day-free") == 5
    nxt = admin_client.get(f"/schedule?week={(MONDAY + timedelta(days=7)).isoformat()}").text
    assert 'aria-current="date"' not in nxt and "Цей тиждень" in nxt
    assert "data-mark" not in nxt  # nothing to mark in the future
    assert admin_client.get("/schedule?week=nonsense").status_code == 200


def test_slots_show_for_the_days_they_were_on_the_schedule(admin_client: TestClient) -> None:
    home = club(admin_client, "Північ")
    g = _group(admin_client, home)
    slots = f"/api/v1/groups/{g['id']}/slots"

    def cells(week: str = "") -> list[tuple[str, str]]:
        found = _week(admin_client, week=week) if week else _week(admin_client)
        return [(c["starts_at"], c["ends_at"]) for c in found]

    # A new training starts today by default: it was not on last week's schedule.
    new = _slot(admin_client, g["id"], WEEKDAY, "07:00", "08:00", started_on=None)
    assert new["started_on"] == TODAY.isoformat()
    assert cells() == [("07:00", "08:00")] and cells(LAST_WEEK) == []
    # Added by mistake and removed at once: gone everywhere.
    assert admin_client.delete(f"{slots}/{new['id']}").status_code == 204
    assert cells() == [] and cells(LAST_WEEK) == []

    # One that was on the schedule since last week and is replaced today.
    old = _slot(admin_client, g["id"], WEEKDAY)
    assert cells() == cells(LAST_WEEK) == [("18:00", "19:30")]
    assert admin_client.delete(f"{slots}/{old['id']}").status_code == 204
    assert admin_client.delete(f"{slots}/{old['id']}").status_code == 404
    assert cells() == [] and admin_client.get(f"/api/v1/groups/{g['id']}").json()["slots"] == []
    _slot(admin_client, g["id"], WEEKDAY, "18:00", "20:00", started_on=None)
    assert cells() == [("18:00", "20:00")]
    assert cells(LAST_WEEK) == [("18:00", "19:30")]  # the past keeps what it was
    long_ago = (MONDAY - timedelta(days=70)).isoformat()
    assert cells(long_ago) == []

    # A training that starts next month is listed in the group and not shown before.
    later = TODAY + timedelta(days=28)
    _slot(admin_client, g["id"], later.isoweekday(), "09:00", "10:00", started_on=later.isoformat())
    assert ("09:00", "10:00") not in cells()
    assert ("09:00", "10:00") in cells(later.isoformat())
    assert "data-slot-later" in admin_client.get(f"/schedule/groups/{g['id']}").text
    r = admin_client.post(
        slots, json={"weekday": 1, "starts_at": "10:00", "ends_at": "11:00", "started_on": "soon"}
    )
    assert r.status_code == 422


# ---- attendance of one group ----------------------------------------------------------


def _sheet_rows(html: str) -> list[str]:
    return re.findall(r'<li id="a-([0-9A-Z]{26})"', html)


def test_group_sheet_lists_the_group_only(admin_client: TestClient) -> None:
    home = club(admin_client, "Північ")
    bjj = discipline(admin_client)
    a = athlete(admin_client, "Груповий", home)  # not tagged with the discipline
    b = athlete(admin_client, "Клубний", home, [bjj])
    g = _group(admin_client, home, discipline_id=bjj, color="amber")
    _members(admin_client, g["id"], a)
    _slot(admin_client, g["id"])

    link = re.search(
        r'href="(/attendance\?source=[^"]+)" data-mark', admin_client.get("/schedule").text
    )
    assert link, "no marking link in today's cell"
    href = link.group(1).replace("&amp;", "&")
    sheet = admin_client.get(href)
    assert sheet.status_code == 200, sheet.text
    assert _sheet_rows(sheet.text) == [a]
    assert "Діти 7–10" in sheet.text and 'name="time" value="18:00"' in sheet.text
    assert f'name="source" value="group:{g["id"]}"' in sheet.text
    # The usual sheet of the club is not changed: the discipline's athletes.
    plain = admin_client.get(f"/attendance?club={home}&discipline={bjj}").text
    assert _sheet_rows(plain) == [b] and "Діти 7–10" not in plain

    token = page_csrf(admin_client, href)
    form = {
        "csrf_token": token,
        "member_club_id": home,
        "held_on": TODAY.isoformat(),
        "discipline_id": bjj,
        "start_time": "18:00",
        "source": f"group:{g['id']}",
        f"mark.{a}": "present",
    }
    saved = admin_client.post("/attendance", data=form, follow_redirects=False)
    assert saved.status_code == 303, saved.text
    session = admin_client.get("/api/v1/attendance/sessions").json()[0]
    assert session["source"] == f"group:{g['id']}" and session["start_time"] == "18:00:00"
    assert session["discipline_id"] == bjj and session["present"] == 1
    detail = admin_client.get(f"/attendance/sessions/{session['id']}").text
    assert "Діти 7–10" in detail

    # The schedule shows it as marked and opens the same session again.
    cell = _week(admin_client)[0]
    assert cell["session_id"] == session["id"] and cell["present"] == 1
    html = admin_client.get("/schedule").text
    assert "data-marked" in html and "Відкрити" in html
    assert _sheet_rows(admin_client.get(href).text) == [a]

    # The group gets another discipline later: today's sheet is still that session.
    other = discipline(admin_client, 1)
    changed = admin_client.patch(f"/api/v1/groups/{g['id']}", json={"discipline_id": other})
    assert changed.status_code == 200, changed.text
    assert 'data-status="present"' in admin_client.get(href).text
    tap = {"source": f"group:{g['id']}", "time": "18:00", "athlete_id": a, "status": "present"}
    r = admin_client.post("/api/v1/attendance/marks", json={**tap, "day": TODAY.isoformat()})
    assert r.status_code == 200 and r.json()["session_id"] == session["id"], r.text
    assert len(admin_client.get("/api/v1/attendance/sessions").json()) == 1
    admin_client.patch(f"/api/v1/groups/{g['id']}", json={"discipline_id": bjj})

    # Somebody outside the group cannot be marked on its sheet.
    form[f"mark.{b}"] = "present"
    refused = admin_client.post("/attendance", data=form, follow_redirects=False)
    assert refused.status_code == 303
    assert admin_client.get("/api/v1/attendance/sessions").json()[0]["present"] == 1

    # A member who left today: still on the recorded sheet and on the sheets of the
    # trainings before, not on a new one. A new member is on all of them.
    c = athlete(admin_client, "Новенький", home)
    admin_client.delete(f"/api/v1/groups/{g['id']}/members/{a}")
    _members(admin_client, g["id"], c)
    assert sorted(_sheet_rows(admin_client.get(href).text)) == sorted([a, c])
    assert _sheet_rows(admin_client.get(href.replace("18%3A00", "20%3A00")).text) == [c]
    week_ago = (TODAY - timedelta(days=7)).isoformat()
    before = admin_client.get(href.replace(TODAY.isoformat(), week_ago)).text
    assert sorted(_sheet_rows(before)) == sorted([a, c])


def test_two_groups_at_the_same_hour_keep_their_own_sheets(admin_client: TestClient) -> None:
    home = club(admin_client, "Північ")
    a, b = athlete(admin_client, "Перший", home), athlete(admin_client, "Другий", home)
    one, two = _group(admin_client, home, "Зал 1"), _group(admin_client, home, "Зал 2")
    _members(admin_client, one["id"], a)
    _members(admin_client, two["id"], b)

    def mark(group: dict, who: str) -> dict:
        body = {
            "member_club_id": home,
            "held_on": TODAY.isoformat(),
            "start_time": "18:00",
            "source": f"group:{group['id']}",
            "marks": [{"athlete_id": who, "status": "present"}],
        }
        r = admin_client.post("/api/v1/attendance/sessions", json=body)
        assert r.status_code in (200, 201), r.text
        return dict(r.json())

    first, second = mark(one, a), mark(two, b)
    assert first["id"] != second["id"]
    assert mark(one, a)["id"] == first["id"]  # marking again reopens the group's session
    # The roster API follows the group as well.
    roster = admin_client.get(
        "/api/v1/attendance/roster",
        params={"source": f"group:{two['id']}", "start_time": "18:00"},
    ).json()
    assert roster["session_id"] == second["id"]
    assert [x["id"] for x in roster["athletes"]] == [b]
    # The group decides the club: a wrong one in the request does not matter.
    other = club(admin_client, "Південь")
    assert admin_client.get("/api/v1/attendance/roster").status_code == 422  # whose?
    body = {
        "member_club_id": other,
        "held_on": TODAY.isoformat(),
        "start_time": "20:00",
        "source": f"group:{one['id']}",
        "marks": [{"athlete_id": a, "status": "present"}],
    }
    r = admin_client.post("/api/v1/attendance/sessions", json=body)
    assert r.status_code == 201 and r.json()["member_club_id"] == home
    # An unknown group is refused.
    body["source"] = "group:nope"
    r = admin_client.post("/api/v1/attendance/sessions", json=body)
    assert r.status_code == 422 and "source" in r.json()["errors"]
    assert (
        admin_client.get(
            "/api/v1/attendance/roster", params={"member_club_id": home, "source": "group:nope"}
        ).status_code
        == 404
    )


def test_group_session_when_its_list_cannot_be_read(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    """Groups switched off, hidden, or no access to them: a recorded group session keeps
    to the people already marked and never grows to the whole club."""
    home = club(admin_client, "Північ", [seed.coach.id])
    a = athlete(admin_client, "Груповий", home)
    others = [athlete(admin_client, f"Клубний{i}", home) for i in range(3)]
    g = _group(admin_client, home)
    _members(admin_client, g["id"], a)
    source = f"group:{g['id']}"
    body = {
        "held_on": TODAY.isoformat(),
        "start_time": "18:00",
        "source": source,
        "marks": [{"athlete_id": a, "status": "present"}],
    }
    r = admin_client.post("/api/v1/attendance/sessions", json=body)
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    href = f"/attendance?source={source}&date={TODAY.isoformat()}&time=18:00"

    # A coach who marks attendance but has no access to groups.
    set_level(admin_client, seed, "attendance", "write")
    page = coach_client.get(f"/attendance?session={sid}").text
    assert _sheet_rows(page) == [a]
    # The group's own sheet is not the coach's: no list instead of it.
    assert _sheet_rows(coach_client.get(href).text) == []
    r = coach_client.get("/api/v1/attendance/roster", params={"source": source})
    assert r.status_code == 404
    # With access to groups the list is the group's; hiding "Розклад" takes it away.
    set_level(admin_client, seed, "training.group", "read")
    assert _sheet_rows(coach_client.get(href).text) == [a]
    ui_set(admin_client, "nav:/schedule", False, seed.coach.id)
    assert coach_client.get("/schedule").status_code == 404
    assert _sheet_rows(coach_client.get(href).text) == []
    r = coach_client.get("/api/v1/attendance/roster", params={"source": source})
    assert r.status_code == 404
    assert _sheet_rows(coach_client.get(f"/attendance?session={sid}").text) == [a]

    # The module switched off for everybody: saving the reopened session adds nobody.
    disable_module(admin_client, "groups")
    page = admin_client.get(f"/attendance?session={sid}").text
    assert _sheet_rows(page) == [a]
    r = admin_client.patch(
        f"/api/v1/attendance/sessions/{sid}",
        json={"marks": [{"athlete_id": a, "status": "excused"}]},
    )
    assert r.status_code == 200, r.text
    assert (r.json()["present"], r.json()["absent"], r.json()["excused"]) == (0, 0, 1)
    r = admin_client.patch(
        f"/api/v1/attendance/sessions/{sid}",
        json={"marks": [{"athlete_id": others[0], "status": "present"}]},
    )
    assert r.status_code == 422
    assert admin_client.get(f"/attendance/sessions/{sid}").status_code == 200


def test_group_keeps_a_discipline_that_was_switched_off(
    admin_client: TestClient, db: Session
) -> None:
    home = club(admin_client, "Північ")
    bjj = discipline(admin_client)
    a = athlete(admin_client, "Перший", home)
    g = _group(admin_client, home, discipline_id=bjj)
    _members(admin_client, g["id"], a)
    row = db.get(Discipline, bjj)
    assert row is not None
    row.is_active = False
    db.commit()
    body = {
        "held_on": TODAY.isoformat(),
        "start_time": "18:00",
        "source": f"group:{g['id']}",
        "marks": [{"athlete_id": a, "status": "present"}],
    }
    r = admin_client.post("/api/v1/attendance/sessions", json=body)
    assert r.status_code == 201 and r.json()["discipline_id"] == bjj, r.text
    # The form still offers the discipline, so saving the group does not drop it.
    form = admin_client.get(f"/schedule/groups/{g['id']}/edit").text
    assert f'<option value="{bjj}" selected>' in form
    assert row.name in admin_client.get(f"/schedule/groups/{g['id']}").text


def test_past_group_session_goes_through_approval(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Північ", [seed.coach.id])
    a = athlete(admin_client, "Перший", home)
    g = _group(admin_client, home)
    _members(admin_client, g["id"], a)
    set_level(admin_client, seed, "attendance", "propose")
    set_level(admin_client, seed, "training.group", "read")
    yesterday = (TODAY - timedelta(days=1)).isoformat()
    body = {
        "held_on": yesterday,
        "start_time": "18:00",
        "source": f"group:{g['id']}",
        "marks": [{"athlete_id": a, "status": "present"}],
    }
    proposal = coach_client.post("/api/v1/attendance/sessions", json=body)
    assert proposal.status_code == 202, proposal.text
    # The athlete leaves the group today: yesterday's proposal can still be approved.
    admin_client.delete(f"/api/v1/groups/{g['id']}/members/{a}")
    change = f"/api/v1/changes/{proposal.json()['change_id']}"
    # The administrator reads the group's name in the proposal, not its id.
    assert "Діти 7–10" in admin_client.get(f"/changes/{proposal.json()['change_id']}").text
    r = admin_client.post(f"{change}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    sessions = admin_client.get("/api/v1/attendance/sessions").json()
    assert len(sessions) == 1 and sessions[0]["source"] == f"group:{g['id']}"
    assert sessions[0]["present"] == 1 and sessions[0]["start_time"] == "18:00:00"
    # Marking that training again is the same session.
    again = admin_client.post("/api/v1/attendance/sessions", json=body)
    assert again.status_code == 200 and again.json()["id"] == sessions[0]["id"]


def test_athletes_and_groups_that_change_club(admin_client: TestClient) -> None:
    home, other = club(admin_client, "Північ"), club(admin_client, "Південь")
    a = athlete(admin_client, "Мандрівник", home)
    g = _group(admin_client, home)
    _members(admin_client, g["id"], a)
    source = f"group:{g['id']}"
    yesterday = (TODAY - timedelta(days=1)).isoformat()
    body = {
        "held_on": yesterday,
        "start_time": "18:00",
        "source": source,
        "marks": [{"athlete_id": a, "status": "present"}],
    }
    old = admin_client.post("/api/v1/attendance/sessions", json=body)
    assert old.status_code == 201 and old.json()["member_club_id"] == home

    # The athlete moves to another member club: no longer counted in the group.
    moved = admin_client.patch(f"/api/v1/athletes/{a}", json={"member_club": other})
    assert moved.status_code == 200, moved.text
    url = f"/api/v1/groups/{g['id']}"
    assert admin_client.get(url).json()["members"] == 0
    assert admin_client.get(f"{url}/members").json() == []
    # So the group can move too, and the athlete does not come alive in it there.
    r = admin_client.patch(url, json={"member_club_id": other})
    assert r.status_code == 200 and r.json()["members"] == 0, r.text
    # Its old session belongs to the old club and is not reopened for the new one.
    assert _members(admin_client, g["id"], a) == [a]
    new = admin_client.post("/api/v1/attendance/sessions", json=body)
    assert new.status_code == 201, new.text
    assert new.json()["id"] != old.json()["id"] and new.json()["member_club_id"] == other
    kept = admin_client.get(f"/api/v1/attendance/sessions/{old.json()['id']}").json()
    assert kept["present"] == 1 and kept["member_club_id"] == home


# ---- access ---------------------------------------------------------------------------


def test_coach_sees_own_clubs_and_needs_write_to_change(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    mine = club(admin_client, "Мій", [seed.coach.id])
    foreign = club(admin_client, "Чужий")
    g = _group(admin_client, mine, "Мої діти", coach_user_id=seed.coach.id)
    hidden = _group(admin_client, foreign, "Чужі діти")
    a = athlete(admin_client, "Свій", mine)
    _slot(admin_client, g["id"])
    _slot(admin_client, hidden["id"])

    # No access by default: no menu entry, no pages, no API.
    assert 'href="/schedule"' not in coach_client.get("/").text
    assert coach_client.get("/schedule").status_code == 403
    assert coach_client.get("/api/v1/groups").status_code == 403

    assert set_level(admin_client, seed, "training.group", "read") == 204
    assert 'href="/schedule"' in coach_client.get("/").text
    assert [x["id"] for x in coach_client.get("/api/v1/groups").json()] == [g["id"]]
    assert coach_client.get(f"/api/v1/groups/{hidden['id']}").status_code == 404
    assert coach_client.get(f"/schedule/groups/{hidden['id']}").status_code == 404
    assert [c["group_id"] for c in _week(coach_client)] == [g["id"]]
    page = coach_client.get(f"/schedule/groups/{g['id']}").text
    assert "data-slot-form" not in page and "data-add-members" not in page
    assert 'href="/schedule/groups/new"' not in coach_client.get("/schedule").text
    assert coach_client.get("/schedule/groups/new").status_code == 403
    assert (
        coach_client.post("/api/v1/groups", json={"name": "x", "member_club_id": mine}).status_code
        == 403
    )
    assert (
        coach_client.post(
            f"/api/v1/groups/{g['id']}/members", json={"athlete_ids": [a]}
        ).status_code
        == 403
    )
    assert coach_client.delete(f"/api/v1/groups/{g['id']}/slots/x").status_code == 403
    # No attendance access: the schedule has no marking links and no marks.
    assert "data-mark" not in coach_client.get("/schedule").text

    assert set_level(admin_client, seed, "training.group", "write") == 204
    assert _members(coach_client, g["id"], a) == [a]
    _slot(coach_client, g["id"], 1 if WEEKDAY != 1 else 2)
    own = _group(coach_client, mine, "Нова")
    assert own["member_club_id"] == mine
    r = coach_client.post("/api/v1/groups", json={"name": "Не моя", "member_club_id": foreign})
    assert r.status_code == 422 and "member_club_id" in r.json()["errors"]
    # "Only my groups" on the schedule.
    assert sorted(c["group_name"] for c in _week(coach_client)) == ["Мої діти", "Мої діти"]
    _slot(coach_client, own["id"])
    # The coach who made "Нова" leads it (K1).
    assert len(_week(coach_client)) == 3 and len(_week(coach_client, mine=True)) == 3
    assert "Лише мої групи" in coach_client.get("/schedule").text

    # With attendance the cell opens the group's sheet; the group roster needs group access.
    assert set_level(admin_client, seed, "attendance", "write") == 204
    html = coach_client.get("/schedule").text
    assert "data-mark" in html
    href = f"/attendance?source=group:{g['id']}&date={TODAY.isoformat()}&time=18:00"
    assert _sheet_rows(coach_client.get(href).text) == [a]
    foreign_sheet = coach_client.get(href.replace(g["id"], hidden["id"])).text
    assert _sheet_rows(foreign_sheet) == []
    assert set_level(admin_client, seed, "training.group", "none") == 204
    assert _sheet_rows(coach_client.get(href).text) == []


def test_home_fact_and_switching_modules_off(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Північ", [seed.coach.id])
    # Led by nobody the viewers are (K1: a responsible person instead of a coach).
    keeper = add_user(db, seed.club, "keeper", "Keeper-Pass-2026!", Role.COACH)
    keeper.email = "keeper@example.test"
    db.commit()
    g = _group(admin_client, home, "Діти", responsible_user_id=keeper.id)
    _slot(admin_client, g["id"], WEEKDAY, "17:00", "18:00")
    other = _group(admin_client, home, "Дорослі", coach_user_id=seed.coach.id)
    _slot(admin_client, other["id"], WEEKDAY, "19:00", "20:30")

    def fact(client: TestClient) -> str:
        html = client.get("/").text
        if 'data-home-fact="schedule_today"' not in html:
            return ""
        start = html.index('data-home-fact="schedule_today"')
        return html[start : html.index("</li>", start)]

    tile = fact(admin_client)
    assert "17:00 Діти" in tile and "19:00 Дорослі" in tile
    assert f"source=group%3A{g['id']}" in tile  # opens the marking sheet

    assert fact(coach_client) == ""
    set_level(admin_client, seed, "training.group", "read")
    tile = fact(coach_client)
    # The coach leads one of the groups: "today" is about that one; no attendance
    # access, so it opens the schedule.
    assert "19:00 Дорослі" in tile and "Діти" not in tile
    assert 'href="/schedule"' in tile and "source=" not in tile

    # Attendance switched off: the schedule stays, without marking.
    disable_module(admin_client, "attendance")
    html = admin_client.get("/schedule")
    assert html.status_code == 200 and "data-mark" not in html.text
    assert "source=" not in fact(admin_client)
    # Groups switched off: no pages, no API, no section on the profile.
    disable_module(admin_client, "groups")
    assert admin_client.get("/schedule").status_code == 404
    assert admin_client.get("/api/v1/groups").status_code == 404
    assert 'href="/schedule"' not in admin_client.get("/").text
    assert fact(admin_client) == ""


def test_empty_schedule_and_plans_say_what_to_do(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    def create(html: str) -> bool:
        return 'href="/schedule/groups/new" class="btn btn-primary mt-3" data-empty-actions' in html

    home = club(admin_client, "Північ", [seed.coach.id])
    south = club(admin_client, "Південь")
    assert create(admin_client.get("/schedule").text)
    assert create(admin_client.get("/schedule/plans").text)
    # A reader of groups and plans gets the explanation without the button.
    set_level(admin_client, seed, "training.group", "read")
    set_level(admin_client, seed, "training.plan", "write")
    assert not create(coach_client.get("/schedule/plans").text)

    _slot(admin_client, _group(admin_client, home, "Діти")["id"])
    # A week before the group's first training: the way to the groups, to add times.
    past = (TODAY - timedelta(days=14)).isoformat()
    empty = admin_client.get(f"/schedule?week={past}").text
    assert 'href="/schedule/groups" data-empty-actions' in empty
    assert (
        'href="/schedule/groups" data-empty-actions'
        not in coach_client.get(f"/schedule?week={past}").text
    )
    # A filter that found nothing offers to drop it.
    week = admin_client.get(f"/schedule?club={south}").text
    assert "data-filter-reset" in week and "data-empty-actions" not in week
    plans = admin_client.get(f"/schedule/plans?club={south}").text
    assert "data-filter-reset" in plans and not create(plans)
