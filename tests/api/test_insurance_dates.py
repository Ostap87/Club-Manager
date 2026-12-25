"""A policy bought for one tournament whose own dates do not cover the days of it."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.modules.competitions.models import Tournament
from app.modules.insurance.models import InsurancePolicy
from app.modules.insurance.service import counts_at, dates_conflict
from tests.api.test_club_today import _run
from tests.api.test_competitions import _tournament
from tests.api.test_insurance import TODAY, _athlete, _d, _policy
from tests.api.test_shop_cabinet import _family
from tests.conftest import page_csrf

FIRST, LAST = date(2026, 10, 15), date(2026, 10, 16)
DAY = timedelta(days=1)
CHECK = "Потрібна перевірка дат"
MISSING = "Немає страховки на дати турніру"


def _pair(
    start: date | None, end: date, bought_for: str | None = "t1"
) -> tuple[InsurancePolicy, Tournament]:
    policy = InsurancePolicy(valid_from=start, valid_until=end, tournament_id=bought_for)
    return policy, Tournament(id="t1", name="Кубок", starts_on=FIRST, ends_on=LAST)


@pytest.mark.parametrize(
    ("start", "end", "counts"),
    [
        (FIRST, LAST, True),  # exactly its days
        (FIRST - DAY, LAST + DAY, True),
        (None, LAST, True),  # no first day: no lower limit is known
        (FIRST, LAST - DAY, False),  # one day too short
        (FIRST + DAY, LAST, False),
        (None, LAST - DAY, False),
        (date(2026, 9, 1), date(2026, 9, 2), False),
    ],
)
def test_the_limits(start: date | None, end: date, counts: bool) -> None:
    p, t = _pair(start, end)
    assert counts_at(p, t) is counts and dates_conflict(p, t) is not counts


def test_a_policy_for_another_tournament_or_a_general_one_never_conflicts() -> None:
    other, t = _pair(FIRST, LAST, bought_for="t2")
    assert not counts_at(other, t) and not dates_conflict(other, t)
    general, t = _pair(FIRST, LAST - DAY, bought_for=None)
    assert not counts_at(general, t) and not dates_conflict(general, t)


def _entered(client: TestClient, **over: str) -> tuple[str, dict[str, Any]]:
    a = _athlete(client)["id"]
    t = _tournament(client, **({"starts_on": _d(20), "ends_on": _d(21)} | over))
    r = client.post(f"/api/v1/athletes/{a}/registrations", json={"tournament_id": t["id"]})
    assert r.status_code == 201, r.text
    return a, t


def _warnings(client: TestClient, t: dict[str, Any]) -> list[str]:
    [reg] = client.get(f"/api/v1/tournaments/{t['id']}/registrations").json()
    return list(reg["warnings"])


def _move(client: TestClient, t: dict[str, Any], first: int, last: int) -> None:
    body = {"starts_on": _d(first), "ends_on": _d(last)}
    r = client.patch(f"/api/v1/tournaments/{t['id']}", json=body)
    assert r.status_code == 200, r.text


def _status(client: TestClient, a: str) -> str:
    [p] = client.get(f"/api/v1/athletes/{a}/insurance").json()
    return str(p["status"])


def _shown(*days: int) -> str:
    return " \u2013 ".join(f"{TODAY + n * DAY:%d.%m.%Y}" for n in days)


def test_a_moved_tournament(admin_client: TestClient) -> None:
    a, t = _entered(admin_client)
    _policy(admin_client, a, tournament_id=t["id"], valid_from=_d(20), valid_until=_d(21))
    card = f"/athletes/{a}"
    sheet = f"/athletes/sheets?ids={a}&tournament={t['id']}"
    assert _warnings(admin_client, t) == [] and _status(admin_client, a) == "upcoming"
    for url in (card, f"/tournaments/{t['id']}", sheet):
        assert CHECK not in admin_client.get(url).text

    _move(admin_client, t, 60, 61)
    assert _warnings(admin_client, t) == ["insurance.warning.dates"]
    assert _status(admin_client, a) == "dates"
    both = f"поліс {_shown(20, 21)}, турнір {_shown(60, 61)}"
    for url in (card, f"/tournaments/{t['id']}", sheet):
        html = admin_client.get(url).text
        assert CHECK in html and both in html, url
        assert MISSING not in html, url
    # The registration is not blocked, and a new policy ends the warning.
    b = _athlete(admin_client, first_name="Друга", phone="+380671112255")["id"]
    _policy(admin_client, b, tournament_id=t["id"], valid_from=_d(20), valid_until=_d(21))
    r = admin_client.post(f"/api/v1/athletes/{b}/registrations", json={"tournament_id": t["id"]})
    assert r.status_code == 201, r.text
    _policy(admin_client, a, valid_until=_d(100))
    regs = admin_client.get(f"/api/v1/tournaments/{t['id']}/registrations").json()
    assert {r["athlete_id"]: r["warnings"] for r in regs} == {
        a: [],
        b: ["insurance.warning.dates"],
    }


def test_one_day_short_and_without_a_first_day(admin_client: TestClient, db: Session) -> None:
    a, t = _entered(admin_client)
    p = _policy(admin_client, a, tournament_id=t["id"], valid_from=_d(20), valid_until=_d(20))
    assert _warnings(admin_client, t) == ["insurance.warning.dates"]
    url = f"/api/v1/athletes/{a}/insurance/{p['id']}"
    assert admin_client.patch(url, json={"valid_until": _d(21)}).status_code == 200
    assert _warnings(admin_client, t) == []
    # Of an old record only the last day is known.
    row = db.get(InsurancePolicy, p["id"])
    assert row is not None
    row.valid_from = None
    db.commit()
    assert _warnings(admin_client, t) == [] and _status(admin_client, a) == "expiring"
    _move(admin_client, t, 21, 22)
    assert _warnings(admin_client, t) == ["insurance.warning.dates"]
    html = admin_client.get(f"/tournaments/{t['id']}").text
    assert f"поліс до {_shown(21)}, турнір {_shown(21, 22)}" in html


def test_another_tournament_on_the_same_days_is_not_insured(admin_client: TestClient) -> None:
    a, t = _entered(admin_client)
    other = _tournament(admin_client, name="Інший", starts_on=_d(20), ends_on=_d(21))
    _policy(admin_client, a, tournament_id=other["id"], valid_from=_d(20), valid_until=_d(21))
    assert _warnings(admin_client, t) == ["insurance.warning.missing"]
    assert _status(admin_client, a) == "upcoming"


def test_the_answer_goes_by_the_tournament_just_chosen(admin_client: TestClient) -> None:
    a, t = _entered(admin_client)
    p = _policy(admin_client, a, valid_from=_d(1), valid_until=_d(2))
    url = f"/api/v1/athletes/{a}/insurance/{p['id']}"
    r = admin_client.patch(url, json={"tournament_id": t["id"]})
    assert r.status_code == 200 and r.json()["status"] == "dates", r.text
    near = _tournament(admin_client, name="Інший", starts_on=_d(1), ends_on=_d(2))
    r = admin_client.patch(url, json={"tournament_id": near["id"]})
    assert r.status_code == 200 and r.json()["status"] == "upcoming", r.text


def test_a_tournament_that_is_over_or_deleted(admin_client: TestClient) -> None:
    a, t = _entered(admin_client)
    _policy(admin_client, a, tournament_id=t["id"], valid_from=_d(-9), valid_until=_d(-8))
    assert _status(admin_client, a) == "dates"  # not merely over: the tournament is ahead
    _move(admin_client, t, -5, -4)
    assert _status(admin_client, a) == "expired"
    _move(admin_client, t, 20, 21)
    assert admin_client.delete(f"/api/v1/tournaments/{t['id']}").status_code == 204
    assert _status(admin_client, a) == "expired"
    assert "data-dates-check" not in admin_client.get(f"/athletes/{a}").text


def test_the_lists_do_not_say_insured(admin_client: TestClient) -> None:
    a, t = _entered(admin_client)
    _policy(admin_client, a, tournament_id=t["id"], valid_from=_d(-1), valid_until=_d(5))
    r = admin_client.get("/api/v1/tournaments/" + t["id"] + "/registrations")
    assert r.json()[0]["warnings"] == ["insurance.warning.dates"]
    assert _run(admin_client, "athletes", ["last_name"], insurance="insured") == []
    assert len(_run(admin_client, "athletes", ["last_name"], insurance="uninsured")) == 1


def test_the_cabinet(app: FastAPI, admin_client: TestClient, db: Session) -> None:
    parent, child, _second = _family(app, admin_client, db)
    t = _tournament(admin_client, starts_on=_d(20), ends_on=_d(21))
    _policy(admin_client, child, tournament_id=t["id"], valid_from=_d(20), valid_until=_d(21))
    page = f"/my/insurance?a={child}"
    assert "Є поліс на змагання, діє до" in parent.get(page).text
    _move(admin_client, t, 60, 61)
    html = parent.get(page).text
    assert "data-dates-check" in html and _shown(60, 61) in html
    assert "Є поліс на змагання, діє до" not in html
    # The days of a tournament hidden from the cabinets are not told, the check is.
    r = admin_client.patch(f"/api/v1/tournaments/{t['id']}", json={"hidden": True})
    assert r.status_code == 200, r.text
    html = parent.get(page).text
    assert "data-dates-check" in html and _shown(20, 21) in html
    assert _shown(60, 61) not in html and _d(60) not in html
    assert "Є поліс на змагання, діє до" not in html


def test_an_old_policy_of_a_moved_tournament_can_be_edited(admin_client: TestClient) -> None:
    a = _athlete(admin_client)["id"]
    t = _tournament(admin_client, starts_on=_d(20), ends_on=_d(21))
    p = _policy(admin_client, a, tournament_id=t["id"], valid_from="", valid_until="")
    assert p["valid_from"] == _d(20)  # the first day of the tournament, for a new one
    url = f"/api/v1/athletes/{a}/insurance/{p['id']}"
    assert admin_client.patch(url, json={"valid_from": None}).json()["valid_from"] is None
    _move(admin_client, t, 60, 61)
    r = admin_client.patch(url, json={"notes": "Уточнити"})
    assert r.status_code == 200, r.text
    assert (r.json()["notes"], r.json()["valid_from"]) == ("Уточнити", None)
    form = {"provider": "ТАС", "valid_from": "", "valid_until": _d(21), "tournament_id": t["id"]}
    form["csrf_token"] = page_csrf(admin_client, f"/athletes/{a}")
    admin_client.post(f"/athletes/{a}/insurance/{p['id']}", data=form)
    [row] = admin_client.get(f"/api/v1/athletes/{a}/insurance").json()
    assert (row["provider"], row["valid_from"], row["valid_until"]) == ("ТАС", None, _d(21))
    # Another tournament: its first day.
    other = _tournament(admin_client, name="Інший", starts_on=_d(15), ends_on=_d(16))
    r = admin_client.patch(url, json={"tournament_id": other["id"]})
    assert r.status_code == 200 and r.json()["valid_from"] == _d(15)
