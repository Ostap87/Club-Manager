"""Federation memberships: the dependent discipline and weight-category fields (HTMX
fragment and server checks) and the federation rank scales."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.modules.athletes.models import Discipline
from app.modules.sport.models import WeightCategory
from tests.api.test_admin import set_level
from tests.api.test_athletes import ADULT
from tests.api.test_member_clubs import _club
from tests.api.test_regalia import _discipline
from tests.api.test_sport import _federation
from tests.conftest import Seed, club_day

CATEGORIES = (
    b"discipline;federation;sex;age_group;attire;name;min_kg;max_kg\n"
    b"bjj_gi;IBJJF;male;Adult;gi;Ibjjf Feather;64;70\n"
    b"bjj_gi;AJP;male;Adult;gi;Ajp Light;62;69\n"
    b"bjj_nogi;AJP;male;Adult;nogi;Ajp Nogi Light;62;69\n"
)


def _categories(client: TestClient) -> dict[str, str]:
    r = client.post(
        "/api/v1/weight-categories/import", files={"file": ("w.csv", CATEGORIES, "text/csv")}
    )
    assert r.status_code == 200, r.text
    return {c["name"]: c["id"] for c in client.get("/api/v1/weight-categories").json()}


def _fields(client: TestClient, athlete_id: str, **params: str):  # type: ignore[no-untyped-def]
    return client.get(f"/athletes/{athlete_id}/federations/fields", params=params)


def test_fields_follow_the_federation(admin_client: TestClient) -> None:
    a = admin_client.post("/api/v1/athletes", json=ADULT).json()
    cats = _categories(admin_client)
    ajp, ibjjf = _federation(admin_client, "AJP"), _federation(admin_client, "IBJJF")
    gi = _discipline(admin_client, "bjj_gi")

    r = _fields(admin_client, a["id"], prefix="fm-new")
    assert r.status_code == 200
    assert 'id="fm-new-deps"' in r.text and "Спершу оберіть федерацію" in r.text

    r = _fields(admin_client, a["id"], prefix="fm-new", federation_id=ajp, discipline_id=gi)
    assert r.status_code == 200, r.text
    assert 'id="fm-new-deps"' in r.text and 'hx-swap-oob="true"' in r.text
    assert "Списки оновлено для федерації AJP." in r.text
    assert "Ajp Light" in r.text
    assert "Ibjjf Feather" not in r.text and "Ajp Nogi Light" not in r.text
    # The federation lists only its own disciplines.
    assert f'value="{gi}"' in r.text
    assert f'value="{_discipline(admin_client, "grappling")}"' not in r.text

    # A category of the previous federation is dropped, with a note.
    r = _fields(
        admin_client,
        a["id"],
        prefix="fm-new",
        federation_id=ajp,
        discipline_id=gi,
        weight_category_id=cats["Ibjjf Feather"],
    )
    assert "Категорію скинуто: вона належала федерації IBJJF." in r.text
    assert f'value="{cats["Ibjjf Feather"]}"' not in r.text

    # A discipline the federation does not hold is dropped, with a note.
    r = _fields(
        admin_client,
        a["id"],
        prefix="fm-new",
        federation_id=ibjjf,
        discipline_id=_discipline(admin_client, "grappling"),
    )
    assert "Дисципліну скинуто: федерація IBJJF її не має." in r.text


def test_fields_reject_bad_prefix_and_unknown_athlete(admin_client: TestClient) -> None:
    a = admin_client.post("/api/v1/athletes", json=ADULT).json()
    assert _fields(admin_client, a["id"], prefix='x"><script>').status_code == 400
    assert _fields(admin_client, "01NOPE", prefix="fm-new").status_code == 404


def test_server_checks_discipline_and_category(admin_client: TestClient) -> None:
    a = admin_client.post("/api/v1/athletes", json=ADULT).json()
    cats = _categories(admin_client)
    url = f"/api/v1/athletes/{a['id']}/federations"
    ajp = _federation(admin_client, "AJP")
    gi, nogi = _discipline(admin_client, "bjj_gi"), _discipline(admin_client, "bjj_nogi")
    base = {"federation_id": ajp, "season": str(club_day().year)}

    r = admin_client.post(url, json={**base, "discipline_id": _discipline(admin_client, "mma")})
    assert r.status_code == 422
    assert "discipline_id" in r.json()["errors"]
    r = admin_client.post(url, json={**base, "weight_category_id": cats["Ibjjf Feather"]})
    assert r.status_code == 422
    assert "weight_category_id" in r.json()["errors"]
    wrong_disc = {**base, "discipline_id": nogi, "weight_category_id": cats["Ajp Light"]}
    assert admin_client.post(url, json=wrong_disc).status_code == 422
    assert admin_client.post(url, json={**base, "discipline_id": "nope"}).status_code == 422

    ok = {**base, "discipline_id": gi, "weight_category_id": cats["Ajp Light"]}
    r = admin_client.post(url, json=ok)
    assert r.status_code == 201, r.text
    assert (r.json()["discipline_id"], r.json()["weight_category_id"]) == (
        gi,
        cats["Ajp Light"],
    )
    page = admin_client.get(f"/athletes/{a['id']}").text
    assert "Ajp Light" in page and 'id="fm-new-deps"' in page


def test_coach_fields_follow_the_permission_level(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    club = _club(admin_client, "Home", [seed.coach.id])
    a = admin_client.post("/api/v1/athletes", json={**ADULT, "member_club": club}).json()
    hidden = admin_client.post(
        "/api/v1/athletes", json={**ADULT, "first_name": "Чужий", "phone": "+380671112299"}
    ).json()
    cats = _categories(admin_client)
    ajp = _federation(admin_client, "AJP")
    params = {"prefix": "fm-new", "federation_id": ajp}
    assert set_level(admin_client, seed, "athlete.core", "read") == 204

    assert _fields(coach_client, a["id"], **params).status_code == 403
    page = coach_client.get(f"/athletes/{a['id']}").text
    assert 'id="personal-h"' in page
    assert 'id="federations"' not in page and "fm-new-deps" not in page

    set_level(admin_client, seed, "athlete.federation", "read")
    assert _fields(coach_client, a["id"], **params).status_code == 403
    page = coach_client.get(f"/athletes/{a['id']}").text
    assert 'id="federations"' in page and "fm-new-deps" not in page

    set_level(admin_client, seed, "athlete.federation", "propose")
    assert _fields(coach_client, a["id"], **params).status_code == 200
    assert _fields(coach_client, hidden["id"], **params).status_code == 404

    url = f"/api/v1/athletes/{a['id']}/federations"
    r = admin_client.post(url, json={"federation_id": ajp, "season": str(club_day().year)})
    assert r.status_code == 201, r.text
    gi = _discipline(admin_client, "bjj_gi")
    change = {"discipline_id": gi, "weight_category_id": cats["Ajp Light"]}
    bad = coach_client.patch(f"{url}/{r.json()['id']}", json={"discipline_id": "nope"})
    assert bad.status_code == 422
    r = coach_client.patch(f"{url}/{r.json()['id']}", json=change)
    assert r.status_code == 202, r.text
    assert admin_client.get(url).json()[0]["discipline_id"] is None
    approve = admin_client.post(f"/api/v1/changes/{r.json()['change_id']}/approve", json={})
    assert approve.status_code == 200, approve.text
    row = admin_client.get(url).json()[0]
    assert (row["discipline_id"], row["weight_category_id"]) == (gi, cats["Ajp Light"])


def test_federation_rank_scales(admin_client: TestClient) -> None:
    feds = {f["short_name"]: f for f in admin_client.get("/api/v1/federations").json()}
    assert feds["IBJJF"]["rank_scales"] == ["bjj", "bjj_kids"]
    assert feds["UWW"]["rank_scales"] == ["sport"]
    page = admin_client.get("/admin/federations").text
    assert "data-rank-scales" in page

    f = feds["UWW"]
    form = {
        "name": f["name"],
        "short_name": f["short_name"],
        "scope": f["scope"],
        "url": f["url"] or "",
        "notes": "",
        "is_active": "true",
        "disciplines": f["disciplines"],
        "rank_scales": ["sport", "bjj", "unknown"],
    }
    r = admin_client.post(f"/admin/federations/{f['id']}", data=form, follow_redirects=False)
    assert r.status_code == 303, r.text
    uww = next(x for x in admin_client.get("/api/v1/federations").json() if x["id"] == f["id"])
    assert sorted(uww["rank_scales"]) == ["bjj", "sport"]


def _delete(db: Session, model: type[Discipline] | type[WeightCategory], row_id: str) -> None:
    row = db.get(model, row_id)
    assert row is not None
    row.deleted_at = utcnow()
    db.commit()


def test_deleted_references_stay_on_the_saved_membership(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    club = _club(admin_client, "Home", [seed.coach.id])
    a = admin_client.post("/api/v1/athletes", json={**ADULT, "member_club": club}).json()
    cats = _categories(admin_client)
    ajp, gi = _federation(admin_client, "AJP"), _discipline(admin_client, "bjj_gi")
    cat = cats["Ajp Light"]
    url = f"/api/v1/athletes/{a['id']}/federations"
    base = {"federation_id": ajp, "season": str(club_day().year)}
    r = admin_client.post(url, json={**base, "discipline_id": gi, "weight_category_id": cat})
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    set_level(admin_client, seed, "athlete.federation", "propose")
    proposal = coach_client.patch(f"{url}/{rid}", json={"member_number": "UA-77"})
    assert proposal.status_code == 202, proposal.text

    _delete(db, WeightCategory, cat)
    _delete(db, Discipline, gi)

    r = admin_client.patch(f"{url}/{rid}", json={"fee_paid": True})
    assert r.status_code == 200, r.text
    assert (r.json()["discipline_id"], r.json()["weight_category_id"]) == (gi, cat)
    change_id = proposal.json()["change_id"]
    approve = admin_client.post(f"/api/v1/changes/{change_id}/approve", json={})
    assert approve.status_code == 200, approve.text
    row = admin_client.get(url).json()[0]
    assert (row["member_number"], row["discipline_id"], row["weight_category_id"]) == (
        "UA-77",
        gi,
        cat,
    )
    page = admin_client.get(f"/athletes/{a['id']}").text
    assert f'value="{cat}" selected' in page and f'value="{gi}" selected' in page
    # A deleted row is no new choice.
    assert admin_client.post(url, json={**base, "weight_category_id": cat}).status_code == 422
    assert admin_client.post(url, json={**base, "discipline_id": gi}).status_code == 422
    other = admin_client.post(url, json=base).json()["id"]
    r = admin_client.patch(f"{url}/{other}", json={"weight_category_id": cat})
    assert r.status_code == 422
