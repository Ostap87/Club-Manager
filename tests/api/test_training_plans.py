"""Training plans: what a group works on in a week, on its own page, in the schedule and
on the group's page; who may read and write them."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi.testclient import TestClient

from tests.api.conftest_b import club, disable_module
from tests.api.test_admin import set_level
from tests.api.test_groups import _group, _slot
from tests.conftest import Seed, page_csrf

TODAY = date.today()
MONDAY = TODAY - timedelta(days=TODAY.isoweekday() - 1)
NEXT = MONDAY + timedelta(days=7)


def _plan(client: TestClient, group_id: str, expect: int = 200, **body: Any) -> dict:
    r = client.put(f"/api/v1/groups/{group_id}/plan", json=body)
    assert r.status_code == expect, r.text
    return dict(r.json())


def _plans(client: TestClient, **params: Any) -> list[dict]:
    r = client.get("/api/v1/plans", params=params)
    assert r.status_code == 200, r.text
    return list(r.json())


def test_plan_of_a_week(admin_client: TestClient) -> None:
    home = club(admin_client, "Північ")
    g, other = _group(admin_client, home, "Дорослі"), _group(admin_client, home, "Діти")
    _slot(admin_client, g["id"])
    assert _plans(admin_client) == []
    assert admin_client.get(f"/api/v1/groups/{g['id']}/plan").status_code == 404

    # Any date of the week names the week; the plan starts on its Monday.
    saved = _plan(
        admin_client,
        g["id"],
        week=(MONDAY + timedelta(days=3)).isoformat(),
        theme="  Проходи   гарду ",
        content="Пн: торреадор\r\nСр: прохід на колінах\n",
    )
    assert saved["week_start"] == MONDAY.isoformat() and saved["theme"] == "Проходи гарду"
    assert saved["content"] == "Пн: торреадор\nСр: прохід на колінах"
    assert [p["group_name"] for p in _plans(admin_client)] == ["Дорослі"]
    assert _plans(admin_client, week=NEXT.isoformat()) == []
    assert admin_client.get(f"/api/v1/groups/{g['id']}/plan").json()["theme"] == "Проходи гарду"

    # Where it shows: the plans page, the schedule cell, the group's page.
    page = admin_client.get("/schedule/plans").text
    assert "Проходи гарду" in page and "Пн: торреадор" in page
    assert page.count("data-plan-text") == 1 and page.count("data-plan-empty") == 1
    assert f'id="plan-{other["id"]}"' in page
    assert "data-cell-theme" in admin_client.get("/schedule").text
    assert "data-cell-theme" not in admin_client.get(f"/schedule?week={NEXT.isoformat()}").text
    group_page = admin_client.get(f"/schedule/groups/{g['id']}").text
    assert "data-group-plan" in group_page and "Проходи гарду" in group_page

    # Writing again changes the same plan; emptying it clears the week.
    again = _plan(admin_client, g["id"], theme="Задня позиція")
    assert again["theme"] == "Задня позиція" and again["content"] is None
    assert len(_plans(admin_client)) == 1
    cleared = _plan(admin_client, g["id"], theme="", content="")
    assert cleared["theme"] == "" and _plans(admin_client) == []
    assert admin_client.get(f"/api/v1/groups/{g['id']}/plan").status_code == 404
    assert "data-cell-theme" not in admin_client.get("/schedule").text

    _plan(admin_client, g["id"], 422, theme="x" * 201)
    _plan(admin_client, g["id"], 422, content="x" * 4001)
    _plan(admin_client, "nope", 404, theme="x")


def test_web_form_and_continuing_an_earlier_plan(admin_client: TestClient) -> None:
    home = club(admin_client, "Північ")
    g = _group(admin_client, home)
    token = page_csrf(admin_client, "/schedule/plans")
    url = f"/schedule/plans/{g['id']}"
    form = {"csrf_token": token, "week": MONDAY.isoformat(), "theme": "Проходи в ноги"}
    r = admin_client.post(url, data={**form, "content": "Вхід в одну ногу"}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == f"/schedule/plans?week={MONDAY.isoformat()}#plan-{g['id']}"
    page = admin_client.get("/schedule/plans").text
    assert "Проходи в ноги" in page and "data-plan-copy" not in page

    # A mistake comes back with what was typed, in the form of that group.
    wrong = admin_client.post(url, data={**form, "theme": "y" * 201})
    assert wrong.status_code == 422 and "Тема задовга" in wrong.text
    assert "y" * 201 in wrong.text and '<details class="mt-3" open>' in wrong.text

    # Next week is empty: the plan can be continued from this week's one.
    nxt = admin_client.get(f"/schedule/plans?week={NEXT.isoformat()}").text
    assert "data-plan-copy" in nxt and "data-plan-empty" in nxt
    copy = admin_client.post(
        f"{url}/copy", data={"csrf_token": token, "week": NEXT.isoformat()}, follow_redirects=False
    )
    assert copy.status_code == 303
    got = admin_client.get(f"/api/v1/groups/{g['id']}/plan", params={"week": NEXT.isoformat()})
    assert got.json()["theme"] == "Проходи в ноги" and got.json()["content"] == "Вхід в одну ногу"
    # A second copy does not overwrite it, and there is nothing earlier than the first.
    admin_client.put(
        f"/api/v1/groups/{g['id']}/plan", json={"week": NEXT.isoformat(), "theme": "Своє"}
    )
    admin_client.post(f"{url}/copy", data={"csrf_token": token, "week": NEXT.isoformat()})
    got = admin_client.get(f"/api/v1/groups/{g['id']}/plan", params={"week": NEXT.isoformat()})
    assert got.json()["theme"] == "Своє"
    before = (MONDAY - timedelta(days=7)).isoformat()
    assert "data-plan-copy" not in admin_client.get(f"/schedule/plans?week={before}").text
    admin_client.post(f"{url}/copy", data={"csrf_token": token, "week": before})
    assert admin_client.get(f"/api/v1/groups/{g['id']}/plan?week={before}").status_code == 404


def test_coach_levels(admin_client: TestClient, coach_client: TestClient, seed: Seed) -> None:
    mine = club(admin_client, "Мій", [seed.coach.id])
    foreign = club(admin_client, "Чужий")
    g = _group(admin_client, mine, "Мої", coach_user_id=seed.coach.id)
    hidden = _group(admin_client, foreign, "Чужі")
    _slot(admin_client, g["id"])
    _plan(admin_client, g["id"], theme="Кидки")
    _plan(admin_client, hidden["id"], theme="Таємне")

    # Groups without plans: the schedule has no themes and no tab.
    set_level(admin_client, seed, "training.group", "write")
    html = coach_client.get("/schedule").text
    assert "data-cell-theme" not in html and 'href="/schedule/plans"' not in html
    assert coach_client.get("/schedule/plans").status_code == 403
    assert coach_client.get("/api/v1/plans").status_code == 403
    assert "data-group-plan" not in coach_client.get(f"/schedule/groups/{g['id']}").text
    _plan(coach_client, g["id"], 403, theme="x")

    # Read: sees the plans of own member clubs, cannot write.
    set_level(admin_client, seed, "training.plan", "read")
    html = coach_client.get("/schedule").text
    assert "data-cell-theme" in html and 'href="/schedule/plans"' in html
    page = coach_client.get("/schedule/plans").text
    assert "Кидки" in page and "Таємне" not in page and "data-plan-form" not in page
    assert [p["theme"] for p in _plans(coach_client)] == ["Кидки"]
    assert coach_client.get(f"/api/v1/groups/{hidden['id']}/plan").status_code == 404
    _plan(coach_client, g["id"], 403, theme="x")
    token = page_csrf(coach_client, "/schedule/plans")
    r = coach_client.post(f"/schedule/plans/{g['id']}", data={"csrf_token": token, "theme": "x"})
    assert r.status_code == 403

    # Write: own clubs only.
    set_level(admin_client, seed, "training.plan", "write")
    assert "data-plan-form" in coach_client.get("/schedule/plans").text
    assert _plan(coach_client, g["id"], theme="Кидки через стегно")["theme"] == "Кидки через стегно"
    _plan(coach_client, hidden["id"], 404, theme="x")
    assert _plans(coach_client, mine=True)[0]["group_name"] == "Мої"

    # A plan needs its group: without access to groups there is nothing to open.
    set_level(admin_client, seed, "training.group", "none")
    assert coach_client.get("/schedule/plans").status_code == 403
    assert coach_client.get("/api/v1/plans").status_code == 403
    disable_module(admin_client, "groups")
    assert admin_client.get("/schedule/plans").status_code == 404
    assert admin_client.get("/api/v1/plans").status_code == 404
