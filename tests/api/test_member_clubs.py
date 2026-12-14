"""Member clubs: admin-only management, coach scoping, club filter; personal documents."""

from __future__ import annotations

from datetime import date

from fastapi.testclient import TestClient

from tests.api.test_admin import set_level
from tests.conftest import Seed

ADULT = {"first_name": "Тарас", "birth_date": date(1990, 1, 1).isoformat()}


def _club(client: TestClient, name: str, coaches: list[str] = ()) -> str:  # type: ignore[assignment]
    r = client.post(
        "/admin/member-clubs",
        data={"name": name, "color": "blue", "sort_order": "1", "coaches": list(coaches)},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    clubs = client.get("/api/v1/member-clubs").json()
    return next(c["id"] for c in clubs if c["name"] == name)


def _athlete(client: TestClient, last: str, club: str | None) -> str:
    r = client.post("/api/v1/athletes", json={**ADULT, "last_name": last, "member_club": club})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _names(client: TestClient, **params: str) -> set[str]:
    r = client.get("/api/v1/athletes", params=params)
    assert r.status_code == 200, r.text
    return {a["last_name"] for a in r.json()["items"]}


def test_only_admin_manages_clubs(admin_client: TestClient, coach_client: TestClient) -> None:
    assert admin_client.get("/admin/member-clubs").status_code == 200
    assert coach_client.get("/admin/member-clubs").status_code == 403
    r = coach_client.post("/admin/member-clubs", data={"name": "X"}, follow_redirects=False)
    assert r.status_code == 403


def test_club_filter_and_coach_scope(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    north = _club(admin_client, "Північ", [seed.coach.id])
    south = _club(admin_client, "Південь")
    _athlete(admin_client, "Північний", north)
    _athlete(admin_client, "Південний", south)
    _athlete(admin_client, "Безклубний", None)

    assert _names(admin_client, club=north) == {"Північний"}
    assert _names(admin_client, club="none") == {"Безклубний"}
    assert len(_names(admin_client)) == 3

    set_level(admin_client, seed, "athlete.core", "write")
    set_level(admin_client, seed, "report", "read")
    # Assigned coach sees only athletes of his clubs, everywhere (list, clubs, reports).
    assert _names(coach_client) == {"Північний"}
    assert [c["id"] for c in coach_client.get("/api/v1/member-clubs").json()] == [north]
    r = coach_client.post(
        "/api/v1/reports/run",
        json={"dataset": "athletes", "filters": {}, "columns": ["last_name"]},
    )
    assert r.status_code == 200, r.text
    assert [row["cells"] for row in r.json()["rows"]] == [["Північний"]]

    # ...and can't move or create athletes into a foreign club.
    r = coach_client.post(
        "/api/v1/athletes", json={**ADULT, "last_name": "Чужий", "member_club": south}
    )
    assert r.status_code == 422
    assert r.json()["errors"]["member_club"] == "athletes.error.club_scope"


def test_unassigned_coach_sees_nobody(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    north = _club(admin_client, "Північ")
    _athlete(admin_client, "Північний", north)
    _athlete(admin_client, "Безклубний", None)
    set_level(admin_client, seed, "athlete.core", "write")
    assert _names(coach_client) == set()
    assert coach_client.get("/api/v1/member-clubs").json() == []
    # ...and can't create athletes without a club of his own.
    r = coach_client.post("/api/v1/athletes", json={**ADULT, "last_name": "Новий"})
    assert r.status_code == 422
    assert r.json()["errors"]["member_club"] == "athletes.error.club_scope"


def test_deleted_club_gives_its_coach_nothing(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    """The delete screen says the athletes stay "without a club": the coach of the deleted
    club must not keep seeing them, and the admin finds them under "without a club"."""
    north = _club(admin_client, "Північ", [seed.coach.id])
    _athlete(admin_client, "Північний", north)
    set_level(admin_client, seed, "athlete.core", "read")
    assert _names(coach_client) == {"Північний"}

    r = admin_client.post(f"/admin/member-clubs/{north}/delete", follow_redirects=False)
    assert r.status_code == 303, r.text

    assert _names(coach_client) == set()
    assert coach_client.get("/api/v1/member-clubs").json() == []
    assert _names(admin_client, club="none") == {"Північний"}
    assert _names(admin_client) == {"Північний"}


def test_identity_hidden_without_permission_and_validated(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    club = _club(admin_client, "Home", [seed.coach.id])
    body = {**ADULT, "last_name": "Документ", "tax_number": "12345", "member_club": club}
    r = admin_client.post("/api/v1/athletes", json=body)
    assert r.status_code == 422
    assert r.json()["errors"]["tax_number"] == "athletes.error.tax_number"

    body |= {"tax_number": "1234567890", "id_doc_type": "id_card", "id_doc_number": "123456789"}
    athlete = admin_client.post("/api/v1/athletes", json=body).json()
    assert athlete["tax_number"] == "1234567890"

    set_level(admin_client, seed, "athlete.core", "read")
    seen = coach_client.get(f"/api/v1/athletes/{athlete['id']}").json()
    assert "tax_number" not in seen
    assert "id_doc_number" not in seen

    set_level(admin_client, seed, "athlete.identity", "read")
    seen = coach_client.get(f"/api/v1/athletes/{athlete['id']}").json()
    assert seen["tax_number"] == "1234567890"


def test_pankration_is_a_default_discipline(admin_client: TestClient) -> None:
    names = [d["name"] for d in admin_client.get("/api/v1/disciplines").json()]
    assert "Pankration" in names
