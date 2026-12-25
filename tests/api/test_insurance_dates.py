"""A policy bought for one tournament whose own dates do not cover the days of it."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app.modules.competitions.models import Tournament
from app.modules.insurance.models import InsurancePolicy
from app.modules.insurance.service import counts_at
from tests.api.test_competitions import _tournament
from tests.api.test_insurance import _athlete, _d, _policy

FIRST, LAST = date(2026, 10, 15), date(2026, 10, 16)
DAY = timedelta(days=1)


def _pair(
    start: date | None, end: date, bought_for: str = "t1"
) -> tuple[InsurancePolicy, Tournament]:
    policy = InsurancePolicy(valid_from=start, valid_until=end, tournament_id=bought_for)
    return policy, Tournament(id="t1", name="Кубок", starts_on=FIRST, ends_on=LAST)


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (date(2026, 9, 1), date(2026, 9, 2)),
        (FIRST, LAST - DAY),
        (FIRST + DAY, LAST),
        (None, LAST - DAY),
        (FIRST, LAST),
        (None, LAST),
    ],
)
def test_today_the_dates_are_not_looked_at(start: date | None, end: date) -> None:
    """The behaviour of 1.5.0: bought for the tournament is enough."""
    assert counts_at(*_pair(start, end)) is True


def test_today_a_moved_tournament_warns_of_nothing(admin_client: TestClient) -> None:
    a = _athlete(admin_client)["id"]
    t = _tournament(admin_client, starts_on=_d(20), ends_on=_d(21))
    url = f"/api/v1/athletes/{a}/registrations"
    assert admin_client.post(url, json={"tournament_id": t["id"]}).status_code == 201
    _policy(admin_client, a, tournament_id=t["id"], valid_from=_d(20), valid_until=_d(21))
    moved = {"starts_on": _d(60), "ends_on": _d(61)}
    r = admin_client.patch(f"/api/v1/tournaments/{t['id']}", json=moved)
    assert r.status_code == 200, r.text
    [reg] = admin_client.get(f"/api/v1/tournaments/{t['id']}/registrations").json()
    assert reg["warnings"] == []
