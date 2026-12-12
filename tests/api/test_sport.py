"""Sport module: reference data (federations, ranks, weight categories) and federation
memberships recorded through the generic athlete-record flow."""

from __future__ import annotations

from datetime import date

from fastapi.testclient import TestClient

from tests.api.test_admin import set_level
from tests.api.test_athletes import ADULT
from tests.api.test_member_clubs import _club
from tests.conftest import Seed


def _federation(client: TestClient, short: str) -> str:
    feds = client.get("/api/v1/federations").json()
    return next(f["id"] for f in feds if f["short_name"] == short)


def test_reference_pages_render_with_builtin_data(admin_client: TestClient) -> None:
    for url in ("/admin/federations", "/admin/ranks", "/admin/weight-categories"):
        r = admin_client.get(url)
        assert r.status_code == 200, url
    shorts = {f["short_name"] for f in admin_client.get("/api/v1/federations").json()}
    assert {"IBJJF", "UWW"} <= shorts
    belts = admin_client.get("/api/v1/ranks", params={"scale": "bjj"}).json()
    assert [b["code"] for b in belts][:2] == ["white", "blue"]


def test_coach_cannot_manage_reference_data(coach_client: TestClient, seed: Seed) -> None:
    assert coach_client.get("/admin/federations").status_code in (303, 403)
    r = coach_client.post(
        "/api/v1/weight-categories/import",
        files={"file": ("w.csv", b"name\n-70\n", "text/csv")},
    )
    assert r.status_code == 403


def test_weight_category_csv_import_upserts(admin_client: TestClient) -> None:
    csv = (
        b"discipline;federation;sex;age_group;attire;name;min_kg;max_kg\n"
        b"bjj_gi;IBJJF;male;Adult;gi;Feather;64;70\n"
        b"bjj_gi;NOPE;male;Adult;gi;Light;70;76\n"
        b"bjj_gi;IBJJF;male;Adult;gi;Middle;80;76\n"
    )
    r = admin_client.post(
        "/api/v1/weight-categories/import", files={"file": ("w.csv", csv, "text/csv")}
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["created"] == 1
    assert [e["line"] for e in body["errors"]] == [3, 4]

    again = csv.replace(b";64;70", b";64.5;70.5")
    body = admin_client.post(
        "/api/v1/weight-categories/import", files={"file": ("w.csv", again, "text/csv")}
    ).json()
    assert (body["created"], body["updated"]) == (0, 1)
    cats = admin_client.get("/api/v1/weight-categories").json()
    feather = next(c for c in cats if c["name"] == "Feather")
    assert float(feather["min_kg"]) == 64.5

    export = admin_client.get("/admin/weight-categories/export.csv")
    assert export.status_code == 200
    assert "Feather" in export.text


def test_membership_crud_and_coach_propose(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    club = _club(admin_client, "Home", [seed.coach.id])
    athlete = admin_client.post("/api/v1/athletes", json={**ADULT, "member_club": club}).json()
    fed = _federation(admin_client, "UFBJJ")
    url = f"/api/v1/athletes/{athlete['id']}/federations"
    season = str(date.today().year)

    r = admin_client.post(url, json={"federation_id": fed, "season": season, "fee_paid": "1"})
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    assert r.json()["fee_paid"] is True
    assert "UFBJJ" in admin_client.get(f"/athletes/{athlete['id']}").text

    # Coach without access sees nothing; with "propose" the write becomes a change request.
    assert coach_client.get(url).status_code == 403
    set_level(admin_client, seed, "athlete.federation", "propose")
    assert len(coach_client.get(url).json()) == 1
    r = coach_client.patch(f"{url}/{rid}", json={"member_number": "UA-77"})
    assert r.status_code == 202, r.text
    change_id = r.json()["change_id"]
    assert admin_client.get(url).json()[0]["member_number"] is None
    r = admin_client.post(f"/api/v1/changes/{change_id}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    assert admin_client.get(url).json()[0]["member_number"] == "UA-77"

    # Nobody but the admin can delete, whatever the matrix says.
    set_level(admin_client, seed, "athlete.federation", "write")
    assert coach_client.delete(f"{url}/{rid}").status_code == 403
    assert admin_client.delete(f"{url}/{rid}").status_code == 204
    assert admin_client.get(url).json() == []


def test_membership_validation(admin_client: TestClient) -> None:
    athlete = admin_client.post("/api/v1/athletes", json=ADULT).json()
    url = f"/api/v1/athletes/{athlete['id']}/federations"
    assert admin_client.post(url, json={"season": "2026"}).status_code == 422
    fed = _federation(admin_client, "IBJJF")
    assert admin_client.post(url, json={"federation_id": fed, "season": "abc"}).status_code == 422
