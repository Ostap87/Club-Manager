"""The athlete list (task L): chips, counts, module filters, access, selection for the CSV
export, the club switch, the empty states and the discipline family rule."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.modules.athletes import basket, list_routes, reports
from tests.api.conftest_b import athlete, club, discipline
from tests.api.test_admin import set_level
from tests.conftest import Seed, page_csrf


def _chips(page: str) -> list[str]:
    row = re.search(r'<ul class="filter-chips"[^>]*>(.*?)</ul>', page, re.S)
    return re.findall(r'data-filter-name="([^"]+)"', row.group(1)) if row else []


def _results(page: str) -> str:
    start = page.index('id="results"')
    return page[start:]


def test_chips_in_order_each_link_drops_only_itself(admin_client: TestClient) -> None:
    d0 = discipline(admin_client, 0)
    athlete(admin_client, "Чипенко", None, [d0])
    page = admin_client.get(f"/athletes?status=active&attire=gi&discipline={d0}").text
    assert _chips(page) == ["discipline", "status", "attire"]
    assert "Статус: " in page and "Одяг: " in page
    links = re.findall(r'<a class="filter-chip-remove" href="([^"]+)"', page)
    assert len(links) == 3
    assert "discipline=" not in links[0] and "status=active" in links[0]
    assert "status=" not in links[1] and f"discipline={d0}" in links[1]
    assert "attire=" not in links[2]
    assert "data-filter-reset" in page
    # Nothing chosen: no chips, no reset.
    assert _chips(admin_client.get("/athletes").text) == []


def test_count_uses_plural_forms(admin_client: TestClient) -> None:
    athlete(admin_client, "Перший", None)
    assert "1 спортсмен<" in admin_client.get("/athletes").text
    athlete(admin_client, "Другий", None)
    assert "2 спортсмени<" in admin_client.get("/athletes").text


def test_empty_filtered_offers_reset_and_trash_has_its_own_text(
    admin_client: TestClient,
) -> None:
    athlete(admin_client, "Активний", None)
    page = admin_client.get("/athletes?status=left").text
    assert 'data-empty="filtered"' in page and "Скинути фільтри" in page
    trash = admin_client.get("/athletes?deleted=1").text
    assert 'data-empty="trash"' in trash and "Серед видалених немає спортсменів." in trash


def test_partial_answer_carries_counts_out_of_band(admin_client: TestClient) -> None:
    athlete(admin_client, "Частковий", None)
    r = admin_client.get(
        "/athletes?status=active", headers={"HX-Request": "true", "HX-Target": "results"}
    )
    assert r.status_code == 200 and "<html" not in r.text
    assert 'id="filter-count-all"' in r.text and 'hx-swap-oob="true"' in r.text
    assert 'id="export-link"' in r.text and "status=active" in r.text


def test_panel_opens_without_script(admin_client: TestClient) -> None:
    page = admin_client.get("/athletes?panel=1").text
    assert re.search(r'id="filter-panel" class="[^"]*is-open', page)
    assert not re.search(
        r'id="filter-panel" class="[^"]*is-open', admin_client.get("/athletes").text
    )


def test_membership_filter_needs_its_right(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    c = club(admin_client, "Абонементний", [seed.coach.id])
    athlete(admin_client, "Безабонементний", c)
    page = admin_client.get("/athletes?f.membership_state=none").text
    assert 'name="f.membership_state"' in page
    assert "f.membership_state" in _chips(page) and "Безабонементний" in _results(page)
    assert "Безабонементний" not in _results(
        admin_client.get("/athletes?f.membership_state=active").text
    )
    # The export file follows the same filter.
    csv = admin_client.get("/athletes/export.csv?f.membership_state=active")
    assert csv.status_code == 200 and "Безабонементний" not in csv.content.decode("utf-8-sig")
    csv = admin_client.get("/athletes/export.csv?f.membership_state=none")
    assert "Безабонементний" in csv.content.decode("utf-8-sig")
    # Without the right: no control, no chip, no effect.
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "membership", "none")
    page = coach_client.get("/athletes?f.membership_state=active").text
    assert 'name="f.membership_state"' not in page
    assert _chips(page) == [] and "Безабонементний" in _results(page)


def test_weight_and_consent_filters_ignored_without_rights(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    c = club(admin_client, "Вагомий", [seed.coach.id])
    athlete(admin_client, "Легкий", c)
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "athlete.weight", "none")
    set_level(admin_client, seed, "athlete.documents", "none")
    page = coach_client.get("/athletes?wmin=200&consent=1").text
    assert 'name="wmin"' not in page and 'name="consent"' not in page
    assert _chips(page) == [] and "Легкий" in _results(page)
    # The admin's filter does filter.
    page = admin_client.get("/athletes?wmin=200").text
    assert _chips(page) == ["wmin wmax"] and "Легкий" not in _results(page)


def test_coach_filter_stays_in_assigned_clubs(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    own = club(admin_client, "Свій", [seed.coach.id])
    other = club(admin_client, "Чужий", [])
    athlete(admin_client, "Свояк", own)
    athlete(admin_client, "Чужинець", other)
    set_level(admin_client, seed, "athlete.core", "read")
    page = coach_client.get(f"/athletes?club={other}").text
    assert "Чужинець" not in page
    page = coach_client.get("/athletes?club=none").text
    assert "Чужинець" not in page
    # One club: no switch; two clubs: the switch, without "no club" for a coach.
    assert "data-club-switch" not in coach_client.get("/athletes").text
    club(admin_client, "Другий свій", [seed.coach.id])
    page = coach_client.get("/athletes").text
    assert "data-club-switch" in page and 'name="club" value="none"' not in page
    admin = admin_client.get("/athletes").text
    assert "data-club-switch" in admin and 'name="club" value="none"' in admin


def test_coach_without_clubs_sees_a_hint_not_a_list(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    athlete(admin_client, "Невидимий", None)
    set_level(admin_client, seed, "athlete.core", "write")
    page = coach_client.get("/athletes").text
    assert 'data-empty="no-clubs"' in page and 'id="athlete-filters"' not in page
    assert "Невидимий" not in page and 'href="/athletes/new"' not in page


def test_family_rule_widens_the_discipline_filter(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    d0, d1 = discipline(admin_client, 0), discipline(admin_client, 1)
    athlete(admin_client, "Батьківський", None, [d0])
    athlete(admin_client, "Варіантний", None, [d1])

    def expand(_db: Any, _ctx: Any, ids: Sequence[str]) -> list[str]:
        return [*ids, d1] if d0 in ids else list(ids)

    page = admin_client.get(f"/athletes?discipline={d0}").text
    assert "Варіантний" not in _results(page)
    monkeypatch.setattr(list_routes, "expand_ids", expand)
    monkeypatch.setattr(reports, "expand_ids", expand)
    page = admin_client.get(f"/athletes?discipline={d0}").text
    results = _results(page)
    assert "Батьківський" in results and "Варіантний" in results
    assert _chips(page) == ["discipline"]  # the chip names the chosen one only
    csv = admin_client.get(f"/athletes/export.csv?discipline={d0}").content.decode("utf-8-sig")
    assert "Варіантний" in csv


def test_selection_from_the_list(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    first = athlete(admin_client, "Вибраний", None)
    second = athlete(admin_client, "Другий", None)
    page = admin_client.get("/athletes?view=table").text
    assert "data-select-page" in page and 'id="csv-select-form"' in page
    token = page_csrf(admin_client, "/athletes")
    r = admin_client.post(
        "/athletes/csv/select", data={"csrf_token": token, "a": [first, second], "on": "1"}
    )
    assert r.status_code == 200 and "Вибрані для експорту: 2" in r.text
    assert 'id="csv-selection-link"' in r.text and 'hx-swap-oob="true"' in r.text
    page = admin_client.get("/athletes?view=table").text
    assert f'value="{first}" data-select-athlete' in page
    assert re.search(r'data-select-page value="[^"]*"[^>]*checked', page)
    r = admin_client.post("/athletes/csv/select", data={"csrf_token": token, "a": [first]})
    assert r.status_code == 200 and "Вибрані для експорту: 1" in r.text
    # No selection column in the trash.
    assert "data-select-page" not in admin_client.get("/athletes?deleted=1&view=table").text
    # Without the export right: no column and no route.
    set_level(admin_client, seed, "athlete.core", "read")
    assert "data-select-athlete" not in coach_client.get("/athletes?view=table").text
    token = page_csrf(coach_client, "/athletes")
    r = coach_client.post(
        "/athletes/csv/select", data={"csrf_token": token, "a": [first], "on": "1"}
    )
    assert r.status_code == 403


def test_selection_over_the_limit_keeps_nothing_and_says_why(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [athlete(admin_client, name, None) for name in ("Ліміт", "Зайвий")]
    monkeypatch.setattr(basket, "MAX_ITEMS", 1)
    token = page_csrf(admin_client, "/athletes")
    r = admin_client.post("/athletes/csv/select", data={"csrf_token": token, "a": ids, "on": "1"})
    assert r.status_code == 422 and "toast" in r.headers.get("hx-trigger", "")
    assert "Вибрані для експорту" in r.text and "Вибрані для експорту: " not in r.text
