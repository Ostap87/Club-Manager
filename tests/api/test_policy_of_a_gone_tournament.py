"""A policy bought for one tournament never says that the athlete is insured in general, also
when the tournament is deleted for good."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.i18n import get_translator
from app.modules.insurance.models import InsurancePolicy
from app.modules.notifications.models import ReminderRule
from app.modules.notifications.rules import _insurance
from tests.api.test_club_today import _run
from tests.api.test_competitions import _tournament
from tests.api.test_insurance import TODAY, _athlete, _d, _policy
from tests.api.test_trash import TRASH
from tests.conftest import Seed, page_csrf


def _gone(client: TestClient) -> tuple[str, dict[str, Any], str]:
    a = _athlete(client)["id"]
    t = _tournament(client, name="Кубок Прикладу", starts_on=_d(3), ends_on=_d(4))
    p = _policy(client, a, tournament_id=t["id"], valid_until=_d(200))
    assert client.delete(f"/api/v1/tournaments/{t['id']}").status_code == 204
    r = client.delete(f"{TRASH}/tournament/{t['id']}")
    assert r.status_code == 204, r.text
    days = [f"{TODAY + timedelta(days=n):%d.%m.%Y}" for n in (3, 4)]
    return a, p, f"Кубок Прикладу ({days[0]}\u2013{days[1]})"


def _only(client: TestClient, a: str) -> dict[str, Any]:
    (p,) = client.get(f"/api/v1/athletes/{a}/insurance").json()
    return dict(p)


def test_it_stays_a_policy_for_that_tournament(admin_client: TestClient) -> None:
    a, _p, event = _gone(admin_client)
    p = _only(admin_client, a)
    assert p["tournament_id"] is None and p["event_name"] == event
    page = admin_client.get(f"/athletes/{a}").text
    assert event in page and f"{event}: турнір видалено" in page
    assert _run(admin_client, "athletes", ["last_name"], insurance="insured") == []
    assert len(_run(admin_client, "athletes", ["last_name"], insurance="uninsured")) == 1


def test_correcting_it_does_not_make_it_general(admin_client: TestClient) -> None:
    a, p, event = _gone(admin_client)
    form = {
        "csrf_token": page_csrf(admin_client, f"/athletes/{a}"),
        "provider": "Інша компанія",
        "valid_until": _d(100),
        "tournament_id": "",
    }
    r = admin_client.post(f"/athletes/{a}/insurance/{p['id']}", data=form, follow_redirects=False)
    assert r.status_code == 303
    now = _only(admin_client, a)
    assert (now["provider"], now["event_name"]) == ("Інша компанія", event)
    # Another tournament takes its place.
    t = _tournament(admin_client, name="Наступний")
    form |= {"tournament_id": t["id"]}
    admin_client.post(f"/athletes/{a}/insurance/{p['id']}", data=form)
    now = _only(admin_client, a)
    assert (now["tournament_id"], now["event_name"]) == (t["id"], None)


def test_reminders_go_by_the_general_policy(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The one for a tournament neither reminds nor hides the general one that ends sooner."""
    a, _p, _event = _gone(admin_client)
    rule = ReminderRule(club_id=seed.club.id)

    def reminded(day: date) -> list[str]:
        return [x.entity_id for x in _insurance(db, rule, TODAY, day)]

    assert reminded(TODAY + timedelta(days=200)) == []
    general = _policy(admin_client, a, valid_until=_d(14))
    assert reminded(TODAY + timedelta(days=14)) == [general["id"]]
    assert db.get(InsurancePolicy, general["id"]).general  # type: ignore[union-attr]


def test_it_does_not_insure_at_another_tournament(admin_client: TestClient) -> None:
    a, _p, _event = _gone(admin_client)
    first = _tournament(admin_client, name="Перший", starts_on=_d(20))
    second = _tournament(admin_client, name="Другий", starts_on=_d(30))
    _policy(admin_client, a, tournament_id=first["id"], valid_until=_d(200))

    def entered(t: dict[str, Any]) -> str:
        url = f"/api/v1/athletes/{a}/registrations"
        r = admin_client.post(url, json={"tournament_id": t["id"]})
        assert r.status_code == 201, r.text
        return str(admin_client.get(f"/tournaments/{t['id']}").text)

    text = get_translator("uk").gettext("insurance.warning.missing")
    assert text not in entered(first)
    assert text in entered(second)
    _policy(admin_client, a, valid_until=_d(100))
    assert text not in admin_client.get(f"/tournaments/{second['id']}").text
