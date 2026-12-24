"""Settings -> Interface: the administrator hides parts of the interface from
coaches, for everyone (club default) or for one coach; hidden pages answer 404."""

from __future__ import annotations

import re

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import Role
from app.modules.athletes.models import AgeGroupDef
from tests.api.conftest_b import athlete, club, discipline, nav_hrefs, set_level
from tests.conftest import Seed, add_user


def ui_set(client: TestClient, element: str, visible: bool | None, user: str = "*") -> None:
    r = client.put(
        "/api/v1/admin/interface", json={"element": element, "user_id": user, "visible": visible}
    )
    assert r.status_code == 204, r.text


def element(client: TestClient, key: str, user: str = "*") -> dict:
    state = client.get("/api/v1/admin/interface", params={"user": user}).json()
    return next(e for s in state["sections"] for e in s["elements"] if e["key"] == key)


def test_hidden_nav_item_is_gone_for_coaches_and_blocked(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    set_level(admin_client, seed, "athlete.core", "read")
    assert 'href="/athletes"' in nav_hrefs(coach_client)
    ui_set(admin_client, "nav:/athletes", False)

    assert 'href="/athletes"' not in nav_hrefs(coach_client)
    assert coach_client.get("/athletes").status_code == 404
    assert coach_client.get("/athletes/export.csv").status_code == 404
    assert coach_client.get("/api/v1/athletes").status_code == 404
    me = coach_client.get("/api/v1/auth/me").json()
    assert "nav:/athletes" in me["hidden_ui"]
    # The administrator always sees everything.
    assert 'href="/athletes"' in nav_hrefs(admin_client)
    assert admin_client.get("/api/v1/athletes").status_code == 200
    assert element(admin_client, "nav:/athletes")["default_visible"] is False

    ui_set(admin_client, "nav:/athletes", True)
    assert coach_client.get("/api/v1/athletes").status_code == 200


def test_per_coach_override_both_ways(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    set_level(admin_client, seed, "athlete.core", "read")
    other = add_user(db, seed.club, "coach2", "Coach2-pass-123456", Role.COACH)
    ui_set(admin_client, "nav:/athletes", False)  # hidden for everyone...
    ui_set(admin_client, "nav:/athletes", True, seed.coach.id)  # ...except this coach
    assert coach_client.get("/api/v1/athletes").status_code == 200
    e = element(admin_client, "nav:/athletes", seed.coach.id)
    assert (e["default_visible"], e["override"], e["visible"]) == (False, True, True)
    assert element(admin_client, "nav:/athletes", other.id)["visible"] is False

    ui_set(admin_client, "nav:/athletes", True)  # shown for everyone...
    ui_set(admin_client, "nav:/sharing", False, seed.coach.id)  # ...one page hidden for one
    assert coach_client.get("/sharing").status_code == 404
    assert element(admin_client, "nav:/sharing", other.id)["visible"] is True

    r = admin_client.post(
        "/admin/interface/reset", data={"user": seed.coach.id}, follow_redirects=False
    )
    assert r.status_code == 303, r.text
    assert element(admin_client, "nav:/sharing", seed.coach.id)["override"] is None


def test_validation_and_access(admin_client: TestClient, coach_client: TestClient) -> None:
    r = admin_client.put("/api/v1/admin/interface", json={"element": "nope", "visible": False})
    assert r.status_code == 422
    r = admin_client.put(
        "/api/v1/admin/interface",
        json={"element": "nav:/athletes", "user_id": "01ARZ3NDEKTSV4RRFFQ69G5FAV"},
    )
    assert r.status_code == 404  # not a coach of the club
    assert coach_client.get("/api/v1/admin/interface").status_code == 403
    keys = {
        e["key"]
        for s in admin_client.get("/api/v1/admin/interface").json()["sections"]
        for e in s["elements"]
    }
    assert "nav:/me" not in keys and "nav:/" not in keys  # home and own profile stay


def test_admin_page_renders(admin_client: TestClient, seed: Seed) -> None:
    r = admin_client.get("/admin/interface")
    assert r.status_code == 200 and 'data-ui-element="nav:/athletes"' in r.text
    r = admin_client.get("/admin/interface", params={"user": seed.coach.id})
    assert r.status_code == 200 and 'name="state"' in r.text
    assert admin_client.get("/admin/interface", params={"user": "x"}).status_code == 404


# ---- parts of sections: athlete filters, membership tabs ------------------------------


def _names(client: TestClient, **params: str | list[str]) -> set[str]:
    r = client.get("/api/v1/athletes", params=params)
    assert r.status_code == 200, r.text
    return {a["last_name"] for a in r.json()["items"]}


def test_hidden_filters_disappear_and_filter_nothing(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    set_level(admin_client, seed, "athlete.core", "read")
    c = club(admin_client, "Клуб", [seed.coach.id])
    d0, d1 = discipline(admin_client, 0), discipline(admin_client, 1)
    athlete(admin_client, "Перший", c, [d0])
    athlete(admin_client, "Другий", c, [d1])
    assert _names(coach_client, discipline=d0) == {"Перший"}
    assert 'name="discipline"' in coach_client.get("/athletes").text

    ui_set(admin_client, "ui:athletes.filter.discipline", False)
    assert _names(coach_client, discipline=d0) == {"Перший", "Другий"}  # parameter ignored
    page = coach_client.get("/athletes").text
    assert 'name="discipline"' not in page and 'name="status"' in page
    assert _names(admin_client, discipline=d0) == {"Перший"}  # admin unaffected

    ui_set(admin_client, "ui:athletes.filter.discipline", True)
    ui_set(admin_client, "ui:athletes.filters", False)  # the whole panel takes its children
    page = coach_client.get("/athletes").text
    assert 'name="discipline"' not in page and 'name="status"' not in page
    assert _names(coach_client, discipline=d0, status="active") == {"Перший", "Другий"}
    assert element(admin_client, "ui:athletes.filter.status")["visible"] is False


def test_hidden_membership_tab_and_plan_filter(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    set_level(admin_client, seed, "membership", "read")
    set_level(admin_client, seed, "membership.payment", "read")  # for the tab of debtors
    # A single club is no choice: its filter is shown from two on.
    club(admin_client, "Перший", [seed.coach.id])
    club(admin_client, "Другий", [seed.coach.id])
    ui_set(admin_client, "ui:membership.tab.expiring", False)
    ui_set(admin_client, "ui:membership.filter.plan", False)
    page = coach_client.get("/membership").text
    assert "tab=expiring" not in page and "tab=debtors" in page
    assert 'name="plan"' not in page and 'name="club"' in page
    # A hand-made URL falls back to the "active" tab.
    r = coach_client.get("/membership", params={"tab": "expiring"})
    assert r.status_code == 200
    assert 'class="tab tab-active" href="/membership?tab=active' in r.text
    assert "tab=expiring" in admin_client.get("/membership").text


# ---- age groups (Settings -> Age groups) ----------------------------------------


def test_age_groups_are_configurable(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    set_level(admin_client, seed, "athlete.core", "read")
    c = club(admin_client, "Клуб", [seed.coach.id])
    athlete(admin_client, "Дорослий", c)  # born 1995
    page = admin_client.get("/admin/age-groups")
    assert page.status_code == 200
    assert 'data-age-group="kids"' in page.text and 'data-age-group="masters"' in page.text
    assert _names(coach_client, age="masters") == {"Дорослий"}

    r = admin_client.post(
        "/admin/age-groups",
        data={"name": "Ветерани 25+", "min_age": "25", "max_age": "", "sort_order": "5"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    r = admin_client.post("/admin/age-groups", data={"name": "", "min_age": "30", "max_age": "20"})
    assert r.status_code == 422
    body = coach_client.get("/athletes").text
    assert "Ветерани 25+" in body
    gid = body.split('name="age" value="')[1].split('"')[0]  # sort_order 5 comes first
    assert _names(coach_client, age=gid) == {"Дорослий"}

    # Switch off the built-in "masters": gone from the filter, matches nobody.
    masters = db.scalars(select(AgeGroupDef).where(AgeGroupDef.code == "masters")).one()
    mid, mmin, mord = masters.id, masters.min_age, masters.sort_order
    r = admin_client.post(
        f"/admin/age-groups/{mid}",
        data={"name": "", "min_age": str(mmin), "max_age": "", "sort_order": str(mord)},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert 'value="masters"' not in coach_client.get("/athletes").text
    assert _names(coach_client, age="masters") == set()
    assert coach_client.get("/admin/age-groups").status_code in (403, 404)


def test_switched_off_discipline_disappears(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    set_level(admin_client, seed, "athlete.core", "read")
    c = club(admin_client, "Клуб", [seed.coach.id])
    items = admin_client.get("/api/v1/disciplines").json()
    mma = next(d for d in items if d["code"] == "mma")
    aid = athlete(admin_client, "Боєць", c, [mma["id"]])
    r = admin_client.post(
        f"/admin/disciplines/{mma['id']}",
        data={
            "name": mma["name"],
            "attire": mma.get("attire") or "",
            "color": mma["color"],
            "sort_order": str(mma["sort_order"]),
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert mma["id"] not in {d["id"] for d in coach_client.get("/api/v1/disciplines").json()}
    assert mma["id"] in {d["id"] for d in admin_client.get("/api/v1/disciplines").json()}
    assert _names(coach_client, discipline=mma["id"]) == set()
    assert coach_client.get(f"/api/v1/athletes/{aid}").json()["disciplines"] == []
    # As a word of its own: three letters like "MMA" also turn up inside ids and tokens.
    page = coach_client.get("/athletes").text
    assert not re.search(rf"(?<![\w-]){re.escape(mma['name'])}(?![\w-])", page)
    assert mma["id"] not in page


# ---- review fixes -----------------------------------------------------------------------


def test_hidden_section_blocks_routes_outside_its_menu_prefix(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    for res in ("athlete.core", "athlete.share", "athlete.insurance", "coach"):
        set_level(admin_client, seed, res, "read")
    home = club(admin_client, "Home", [seed.coach.id])
    a = athlete(admin_client, "Hidden", home)
    assert coach_client.get("/api/v1/athlete-shares").status_code == 200
    assert coach_client.get("/api/v1/coach-assignments").status_code != 404
    profile = coach_client.get(f"/athletes/{a}").text
    assert 'id="insurance"' in profile

    ui_set(admin_client, "nav:/sharing", False)
    ui_set(admin_client, "nav:/coaches", False)
    ui_set(admin_client, "nav:/insurance", False)
    assert coach_client.get("/api/v1/athlete-shares").status_code == 404
    assert coach_client.get("/api/v1/coach-assignments").status_code == 404
    # Insurance routes live under /athletes/{id}/insurance: the whole module is off.
    r = coach_client.post(f"/athletes/{a}/insurance", data={}, follow_redirects=False)
    assert r.status_code == 404
    assert 'id="insurance"' not in coach_client.get(f"/athletes/{a}").text
    # Own profile and the athletes section stay.
    assert coach_client.get("/me").status_code == 200
    assert coach_client.get(f"/api/v1/athletes/{a}").status_code == 200
    # The administrator is not affected.
    assert admin_client.get("/api/v1/athlete-shares").status_code == 200


def test_athlete_photos_stay_reachable_when_the_section_is_hidden(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    set_level(admin_client, seed, "athlete.core", "read")
    a = athlete(admin_client, "Photo", club(admin_client, "Home", [seed.coach.id]))
    before = coach_client.get(f"/athletes/{a}/photo").status_code
    ui_set(admin_client, "nav:/athletes", False)
    assert coach_client.get(f"/athletes/{a}").status_code == 404
    # Attendance, memberships and teams show athlete photos: same answer as before.
    assert coach_client.get(f"/athletes/{a}/photo").status_code == before


def test_age_groups_are_not_written_while_pages_are_read(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    set_level(admin_client, seed, "athlete.core", "read")
    athlete(admin_client, "Reader", club(admin_client, "Home", [seed.coach.id]))
    assert coach_client.get("/athletes").status_code == 200
    assert coach_client.get("/api/v1/athletes", params={"age": "adults"}).status_code == 200
    db.expire_all()
    assert db.scalars(select(AgeGroupDef)).all() == []  # built-ins used from memory
    assert admin_client.get("/admin/age-groups").status_code == 200
    db.expire_all()
    codes = sorted(g.code or "" for g in db.scalars(select(AgeGroupDef)))
    assert len(codes) == 4 and len(set(codes)) == 4


def test_switched_off_discipline_stays_linked_through_edits(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    from app.modules.athletes.models import Athlete

    first, second = discipline(admin_client, 0), discipline(admin_client, 1)
    a = athlete(admin_client, "Keeper", club(admin_client, "Home"), [first, second])
    item = next(d for d in admin_client.get("/api/v1/disciplines").json() if d["id"] == first)
    r = admin_client.post(  # no "is_active" in the form: switched off
        f"/admin/disciplines/{first}",
        data={
            "name": item["name"],
            "attire": item.get("attire") or "",
            "color": item["color"],
            "sort_order": str(item["sort_order"]),
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    # An ordinary edit sends back the active disciplines only.
    r = admin_client.patch(f"/api/v1/athletes/{a}", json={"nickname": "K", "disciplines": [second]})
    assert r.status_code == 200, r.text
    db.expire_all()
    row = db.get(Athlete, a)
    assert row is not None
    assert sorted(d.id for d in row.disciplines) == sorted([first, second])


def test_new_modules_are_hideable(admin_client: TestClient) -> None:
    keys = {
        e["key"]
        for s in admin_client.get("/api/v1/admin/interface").json()["sections"]
        for e in s["elements"]
    }
    assert {"nav:/telegram", "widget:telegram_unread", "nav:/mail", "widget:mail_unread"} <= keys
