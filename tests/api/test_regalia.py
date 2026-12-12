"""Regalia: belt and stripe history, sport ranks, titles, current-rank derivation,
profile rendering and report filters."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.api.test_admin import set_level
from tests.api.test_athletes import ADULT
from tests.api.test_member_clubs import _club
from tests.conftest import Seed


def _rank(client: TestClient, scale: str, code: str) -> str:
    ranks = client.get("/api/v1/ranks", params={"scale": scale}).json()
    return next(r["id"] for r in ranks if r["code"] == code)


def _discipline(client: TestClient, code: str) -> str:
    return next(d["id"] for d in client.get("/api/v1/disciplines").json() if d["code"] == code)


def test_belt_history_derives_current_rank_and_dates(admin_client: TestClient) -> None:
    a = admin_client.post("/api/v1/athletes", json=ADULT).json()
    url = f"/api/v1/athletes/{a['id']}/ranks"
    white, blue = _rank(admin_client, "bjj", "white"), _rank(admin_client, "bjj", "blue")
    for rank, stripes, on in (
        (white, 0, "2022-01-10"),
        (white, 4, "2022-12-01"),
        (blue, 0, "2023-06-01"),
        (blue, 1, "2024-02-15"),
    ):
        r = admin_client.post(url, json={"rank_id": rank, "stripes": stripes, "awarded_on": on})
        assert r.status_code == 201, r.text
    grappling = _discipline(admin_client, "grappling")
    r = admin_client.post(
        url,
        json={
            "rank_id": _rank(admin_client, "sport", "kms"),
            "awarded_on": "2024-05-01",
            "discipline_id": grappling,
        },
    )
    assert r.status_code == 201, r.text

    current = admin_client.get(f"/api/v1/athletes/{a['id']}/current-ranks").json()
    belt = next(c for c in current if c["scale"] == "bjj")
    assert (belt["rank_id"], belt["stripes"]) == (blue, 1)
    assert (belt["since"], belt["stripe_since"]) == ("2023-06-01", "2024-02-15")
    sport = next(c for c in current if c["scale"] == "sport")
    assert sport["discipline_id"] == grappling

    page = admin_client.get(f"/athletes/{a['id']}")
    assert page.status_code == 200
    assert "belt-blue" in page.text and 'id="regalia"' in page.text

    t = admin_client.post(
        f"/api/v1/athletes/{a['id']}/titles", json={"kind": "title", "name": "Чемпіон"}
    )
    assert t.status_code == 201, t.text


def test_award_validation(admin_client: TestClient) -> None:
    a = admin_client.post("/api/v1/athletes", json=ADULT).json()
    url = f"/api/v1/athletes/{a['id']}/ranks"
    blue = _rank(admin_client, "bjj", "blue")
    assert admin_client.post(url, json={"awarded_on": "2024-01-01"}).status_code == 422
    too_many = {"rank_id": blue, "stripes": 5, "awarded_on": "2024-01-01"}
    assert admin_client.post(url, json=too_many).status_code == 422
    future = {"rank_id": blue, "awarded_on": "2999-01-01"}
    assert admin_client.post(url, json=future).status_code == 422
    # A sport rank needs the discipline it was awarded in.
    no_disc = {"rank_id": _rank(admin_client, "sport", "r1"), "awarded_on": "2024-01-01"}
    assert admin_client.post(url, json=no_disc).status_code == 422


def test_coach_propose_and_no_delete(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    club = _club(admin_client, "Home", [seed.coach.id])
    a = admin_client.post("/api/v1/athletes", json={**ADULT, "member_club": club}).json()
    url = f"/api/v1/athletes/{a['id']}/ranks"
    body = {"rank_id": _rank(admin_client, "bjj", "white"), "awarded_on": "2024-01-01"}

    assert coach_client.get(url).status_code == 403
    set_level(admin_client, seed, "athlete.regalia", "propose")
    r = coach_client.post(url, json=body)
    assert r.status_code == 202, r.text
    assert admin_client.get(url).json() == []
    approve = admin_client.post(f"/api/v1/changes/{r.json()['change_id']}/approve", json={})
    assert approve.status_code == 200, approve.text
    rid = admin_client.get(url).json()[0]["id"]

    set_level(admin_client, seed, "athlete.regalia", "write")
    assert coach_client.delete(f"{url}/{rid}").status_code == 403
    assert admin_client.delete(f"{url}/{rid}").status_code == 204


def test_report_filters_by_current_belt(admin_client: TestClient) -> None:
    white, blue = _rank(admin_client, "bjj", "white"), _rank(admin_client, "bjj", "blue")
    promoted = admin_client.post("/api/v1/athletes", json=ADULT).json()
    still_white = admin_client.post(
        "/api/v1/athletes", json={**ADULT, "first_name": "Інший", "phone": "+380671112233"}
    ).json()
    for athlete, ranks in ((promoted, (white, blue)), (still_white, (white,))):
        for i, rank in enumerate(ranks):
            r = admin_client.post(
                f"/api/v1/athletes/{athlete['id']}/ranks",
                json={"rank_id": rank, "awarded_on": f"202{i + 2}-01-01"},
            )
            assert r.status_code == 201, r.text

    r = admin_client.get(
        "/reports/export.csv",
        params={"ds": "athletes", "f.rank": white, "c": ["first_name", "belt", "belt_since"]},
    )
    assert r.status_code == 200, r.text
    lines = r.text.strip().splitlines()
    assert len(lines) == 2
    assert "Інший" in lines[1]
