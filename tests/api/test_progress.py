"""Athlete progress history: weight, rank ladder and achievements on the profile, as a
page and as the dialog fragment; permissions, club scope and module toggles."""

from __future__ import annotations

from datetime import date

from fastapi.testclient import TestClient

from app.modules.regalia.progress import months_between
from tests.api.conftest_b import disable_module
from tests.api.test_admin import set_level
from tests.api.test_athletes import ADULT
from tests.api.test_member_clubs import _club
from tests.api.test_regalia import _rank
from tests.conftest import Seed

HX = {"HX-Request": "true"}


def _athlete(client: TestClient, **over: object) -> str:
    r = client.post("/api/v1/athletes", json={**ADULT, **over})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _fill(client: TestClient, athlete_id: str) -> None:
    for on, kg in (("2024-01-10", "72.5"), ("2024-06-01", "70.0"), ("2025-01-15", "74.0")):
        r = client.post(
            f"/api/v1/athletes/{athlete_id}/weights", json={"measured_on": on, "weight_kg": kg}
        )
        assert r.status_code == 201, r.text
    url = f"/api/v1/athletes/{athlete_id}/ranks"
    white, blue = _rank(client, "bjj", "white"), _rank(client, "bjj", "blue")
    for rank, stripes, on in ((white, 0, "2022-01-10"), (blue, 0, "2023-06-01")):
        r = client.post(url, json={"rank_id": rank, "stripes": stripes, "awarded_on": on})
        assert r.status_code == 201, r.text
    r = client.post(
        f"/api/v1/athletes/{athlete_id}/results",
        json={"event_name": "Lviv Cup", "event_date": "2024-03-10", "place": 1},
    )
    assert r.status_code == 201, r.text


def test_months_between() -> None:
    assert months_between(date(2022, 1, 10), date(2023, 6, 1)) == 16
    assert months_between(date(2022, 1, 10), date(2023, 6, 10)) == 17
    assert months_between(date(2024, 5, 1), date(2024, 5, 1)) == 0


def test_progress_page_dialog_and_profile(admin_client: TestClient) -> None:
    a = _athlete(admin_client)
    _fill(admin_client, a)

    page = admin_client.get(f"/athletes/{a}/progress")
    assert page.status_code == 200, page.text
    html = page.text
    assert "<html" in html
    for marker in (
        'data-progress-block="weight"',
        'data-progress-block="ranks"',
        'data-progress-block="achievements"',
        'data-progress-block="timeline"',
    ):
        assert marker in html
    # Weight summary: first, last, change and range over all weigh-ins.
    assert "72,5 кг" in html and "74 кг" in html and "+1,5 кг" in html
    assert "70–74 кг" in html
    # Rank ladder: blue belt 16 months after white; the achievement is listed.
    assert "+16 місяців" in html
    assert "Lviv Cup" in html

    frag = admin_client.get(f"/athletes/{a}/progress", headers=HX)
    assert frag.status_code == 200
    assert "<html" not in frag.text
    assert 'id="progress-dialog-h"' in frag.text and 'data-progress-block="ranks"' in frag.text

    profile = admin_client.get(f"/athletes/{a}").text
    assert 'id="progress"' in profile and 'id="progress-dialog"' in profile
    # The progress is the first block of the history tab, no longer a header button.
    head = profile.split("data-profile-head")[1].split("profile-tabs")[0]
    assert "data-progress-open" not in head
    assert "+1,5 кг за 3 зважування" in profile  # a plural form, a decimal comma
    r = admin_client.post(
        f"/api/v1/athletes/{a}/weights", json={"measured_on": "2025-02-01", "weight_kg": "73"}
    )
    assert r.status_code == 201, r.text
    r = admin_client.post(
        f"/api/v1/athletes/{a}/weights", json={"measured_on": "2025-03-01", "weight_kg": "71.2"}
    )
    assert r.status_code == 201, r.text
    assert "-1,3 кг за 5 зважувань" in admin_client.get(f"/athletes/{a}").text

    roster = admin_client.get("/athletes", params={"view": "table"}).text
    assert 'id="progress-dialog"' in roster
    assert f'data-progress-open="/athletes/{a}/progress"' in roster


def test_empty_history_shows_per_block_messages(admin_client: TestClient) -> None:
    a = _athlete(admin_client)
    html = admin_client.get(f"/athletes/{a}/progress").text
    assert 'data-progress-block="weight"' in html and "Зважувань ще немає" in html
    assert "Поясів, розрядів і звань ще не записано" in html
    assert "Результатів змагань ще немає" in html
    assert "data-progress-ranks" not in html and "data-progress-achievements" not in html


def test_blocks_hidden_when_source_module_is_off(admin_client: TestClient) -> None:
    a = _athlete(admin_client)
    _fill(admin_client, a)
    disable_module(admin_client, "regalia")
    html = admin_client.get(f"/athletes/{a}/progress").text
    assert 'data-progress-block="ranks"' not in html
    assert 'data-progress-block="achievements"' in html
    disable_module(admin_client, "competitions")
    html = admin_client.get(f"/athletes/{a}/progress").text
    assert 'data-progress-block="achievements"' not in html
    assert 'data-progress-block="weight"' in html


def test_coach_sees_only_permitted_blocks(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    north = _club(admin_client, "Північ", [seed.coach.id])
    a = _athlete(admin_client, member_club=north)
    _fill(admin_client, a)
    for res in ("athlete.core", "athlete.weight", "athlete.regalia", "athlete.results"):
        assert set_level(admin_client, seed, res, "read") == 204
    html = coach_client.get(f"/athletes/{a}/progress").text
    for key in ("weight", "ranks", "achievements"):
        assert f'data-progress-block="{key}"' in html

    set_level(admin_client, seed, "athlete.weight", "none")
    set_level(admin_client, seed, "athlete.regalia", "none")
    html = coach_client.get(f"/athletes/{a}/progress").text
    assert 'data-progress-block="weight"' not in html
    assert 'data-progress-block="ranks"' not in html
    assert "72,5 кг" not in html  # weigh-ins leave the timeline too
    assert 'data-progress-block="achievements"' in html

    set_level(admin_client, seed, "athlete.core", "none")
    assert coach_client.get(f"/athletes/{a}/progress").status_code == 403


def test_coach_cannot_open_foreign_club_history(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    north = _club(admin_client, "Північ", [seed.coach.id])
    south = _club(admin_client, "Південь")
    own = _athlete(admin_client, last_name="Свій", member_club=north)
    foreign = _athlete(admin_client, last_name="Чужий", member_club=south)
    set_level(admin_client, seed, "athlete.core", "read")
    assert coach_client.get(f"/athletes/{own}/progress").status_code == 200
    assert coach_client.get(f"/athletes/{foreign}/progress").status_code == 404
    assert coach_client.get(f"/athletes/{foreign}/progress", headers=HX).status_code == 404
