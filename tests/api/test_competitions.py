"""Competitions: tournaments, registrations, results, permissions, reports and pages."""

from __future__ import annotations

import re
from datetime import timedelta

from fastapi.testclient import TestClient

from tests.api.test_admin import set_level
from tests.api.test_athletes import ADULT
from tests.api.test_member_clubs import _club
from tests.conftest import Seed, club_day, page_csrf

SOON = (club_day() + timedelta(days=20)).isoformat()
PAST = (club_day() - timedelta(days=40)).isoformat()


def _tournament(client: TestClient, **over: str) -> dict:
    body = {"name": "Kyiv Open", "starts_on": SOON, "location": "Київ", **over}
    r = client.post("/api/v1/tournaments", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _discipline(client: TestClient, code: str) -> str:
    return next(d["id"] for d in client.get("/api/v1/disciplines").json() if d["code"] == code)


def test_tournament_crud_and_validation(admin_client: TestClient) -> None:
    t = _tournament(admin_client, level="national")
    assert t["level"] == "national" and t["registrations"] == 0
    bad = {"name": "X", "starts_on": SOON, "ends_on": PAST}
    assert admin_client.post("/api/v1/tournaments", json=bad).status_code == 422
    no_name = {"starts_on": SOON}
    assert admin_client.post("/api/v1/tournaments", json=no_name).status_code == 422
    bad_url = {"name": "X", "starts_on": SOON, "url": "ftp://x"}
    assert admin_client.post("/api/v1/tournaments", json=bad_url).status_code == 422

    r = admin_client.patch(
        f"/api/v1/tournaments/{t['id']}", json={"name": "Kyiv Open 2", "starts_on": SOON}
    )
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Kyiv Open 2"
    assert [x["id"] for x in admin_client.get("/api/v1/tournaments").json()] == [t["id"]]
    assert admin_client.delete(f"/api/v1/tournaments/{t['id']}").status_code == 204
    assert admin_client.get("/api/v1/tournaments").json() == []


def test_registration_and_duplicate(admin_client: TestClient) -> None:
    a = admin_client.post("/api/v1/athletes", json=ADULT).json()
    t = _tournament(admin_client)
    gi = _discipline(admin_client, "bjj_gi")
    url = f"/api/v1/athletes/{a['id']}/registrations"
    body = {"tournament_id": t["id"], "discipline_id": gi, "weight_class": "-76"}
    r = admin_client.post(url, json=body)
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "registered"
    assert admin_client.post(url, json=body).status_code == 422
    regs = admin_client.get(f"/api/v1/tournaments/{t['id']}/registrations").json()
    assert [x["athlete_id"] for x in regs] == [a["id"]]
    assert admin_client.get(f"/api/v1/tournaments/{t['id']}").json()["registrations"] == 1


def test_result_validation_and_tournament_defaults(admin_client: TestClient) -> None:
    a = admin_client.post("/api/v1/athletes", json=ADULT).json()
    url = f"/api/v1/athletes/{a['id']}/results"
    past = _tournament(admin_client, name="Lviv Cup", starts_on=PAST, location="Львів")

    r = admin_client.post(
        url,
        json={"tournament_id": past["id"], "place": 1, "wins": 3, "wins_submission": 2},
    )
    assert r.status_code == 201, r.text
    res = r.json()
    assert (res["event_name"], res["event_date"], res["location"]) == ("Lviv Cup", PAST, "Львів")
    assert (res["fights"], res["wins"], res["place"]) == (3, 3, 1)
    assert res["age_at_event"] is not None

    future = {"event_name": "X", "event_date": SOON, "place": 0}
    assert admin_client.post(url, json=future).status_code == 422
    too_many = {"event_name": "X", "event_date": PAST, "fights": 2, "wins": 2, "losses": 1}
    assert admin_client.post(url, json=too_many).status_code == 422
    methods = {"event_name": "X", "event_date": PAST, "wins": 1, "wins_ko": 1, "wins_points": 1}
    assert admin_client.post(url, json=methods).status_code == 422
    assert admin_client.post(url, json={"place": 2}).status_code == 422

    results = admin_client.get(f"/api/v1/tournaments/{past['id']}/results").json()
    assert [x["id"] for x in results] == [res["id"]]


def test_coach_permissions(admin_client: TestClient, coach_client: TestClient, seed: Seed) -> None:
    club = _club(admin_client, "Home", [seed.coach.id])
    a = admin_client.post("/api/v1/athletes", json={**ADULT, "member_club": club}).json()
    url = f"/api/v1/athletes/{a['id']}/results"
    body = {"event_name": "Cup", "event_date": PAST, "place": 2}

    assert coach_client.get(url).status_code == 403
    assert coach_client.post("/api/v1/tournaments", json={"name": "X"}).status_code == 403

    set_level(admin_client, seed, "athlete.results", "propose")
    r = coach_client.post(url, json=body)
    assert r.status_code == 202, r.text
    assert admin_client.get(url).json() == []
    ok = admin_client.post(f"/api/v1/changes/{r.json()['change_id']}/approve", json={})
    assert ok.status_code == 200, ok.text
    rid = admin_client.get(url).json()[0]["id"]

    set_level(admin_client, seed, "athlete.results", "write")
    assert coach_client.post(url, json=body).status_code == 201
    assert coach_client.delete(f"{url}/{rid}").status_code == 403

    set_level(admin_client, seed, "tournament", "write")
    t = _tournament(coach_client)
    assert coach_client.delete(f"/api/v1/tournaments/{t['id']}").status_code == 403


def test_report_filter_and_columns(admin_client: TestClient) -> None:
    champ = admin_client.post("/api/v1/athletes", json=ADULT).json()
    other = admin_client.post(
        "/api/v1/athletes", json={**ADULT, "first_name": "Інший", "phone": "+380671112233"}
    ).json()
    for athlete, place in ((champ, 1), (other, 0)):
        r = admin_client.post(
            f"/api/v1/athletes/{athlete['id']}/results",
            json={"event_name": "Cup", "event_date": PAST, "place": place, "wins": 2},
        )
        assert r.status_code == 201, r.text

    r = admin_client.get(
        "/reports/export.csv",
        params={
            "ds": "athletes",
            "f.medals": "medal",
            "c": ["first_name", "medals", "results_count", "fight_record"],
        },
    )
    assert r.status_code == 200, r.text
    lines = r.text.strip().splitlines()
    assert len(lines) == 2, lines
    assert "Інший" not in lines[1] and "2\u20130" in lines[1]


def test_pages_render(admin_client: TestClient) -> None:
    a = admin_client.post("/api/v1/athletes", json=ADULT).json()
    t = _tournament(admin_client)
    admin_client.post(f"/api/v1/athletes/{a['id']}/registrations", json={"tournament_id": t["id"]})
    admin_client.post(
        f"/api/v1/athletes/{a['id']}/results",
        json={"event_name": "Cup", "event_date": PAST, "place": 3},
    )
    for path in (
        "/tournaments",
        f"/tournaments/{t['id']}",
        "/results",
        "/results?place=medal",
        f"/athletes/{a['id']}",
        "/",
    ):
        r = admin_client.get(path)
        assert r.status_code == 200, (path, r.text[:500])
        assert "competitions." not in r.text, path  # no untranslated keys
    assert "Kyiv Open" in admin_client.get("/").text


def test_results_empty_states_and_place_in_words(admin_client: TestClient) -> None:
    page = admin_client.get("/results").text
    assert 'data-empty="none"' in page and 'href="/tournaments"' in page
    assert page.count("Результатів змагань ще немає") == 1
    a = admin_client.post("/api/v1/athletes", json=ADULT).json()
    admin_client.post(
        f"/api/v1/athletes/{a['id']}/results",
        json={"event_name": "Cup", "event_date": PAST, "place": 0},
    )
    page = admin_client.get("/results").text
    # The table scrolls in a named, focusable box; "Участь" is read, not only the dot.
    assert 'role="region"' in page and 'class="sr-only">Участь</span>' in page
    # On a phone the row opens by a tap, and every column is in it under its name.
    assert "hidden sm:table-cell" not in page and page.count('class="row-toggle"') == 3
    for label in ("Дисципліна", "Вагова категорія", "Вік"):
        assert f'data-label="{label}"' in page
    page = admin_client.get("/results?place=1").text
    assert 'data-empty="filtered"' in page
    assert 'href="/results" data-filter-reset data-empty-actions' in page


def test_web_bulk_register_and_status(admin_client: TestClient) -> None:
    a = admin_client.post("/api/v1/athletes", json=ADULT).json()
    t = _tournament(admin_client)
    token = page_csrf(admin_client, f"/tournaments/{t['id']}")
    r = admin_client.post(
        f"/tournaments/{t['id']}/register",
        data={"csrf_token": token, "athlete_ids": [a["id"]]},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303), r.text[:300]
    regs = admin_client.get(f"/api/v1/tournaments/{t['id']}/registrations").json()
    assert len(regs) == 1
    page = admin_client.get(f"/tournaments/{t['id']}").text
    # Each status select is named after its athlete, not just «Статус».
    assert re.search(rf'for="st-{regs[0]["id"]}">Статус: [^<]*Шевченко[^<]*</label>', page)
    r = admin_client.post(
        f"/tournaments/{t['id']}/registrations/{regs[0]['id']}/status",
        data={"csrf_token": token, "status": "confirmed"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303), r.text[:300]
    regs = admin_client.get(f"/api/v1/tournaments/{t['id']}/registrations").json()
    assert regs[0]["status"] == "confirmed"
