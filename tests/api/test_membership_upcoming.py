"""A membership that has not begun yet: it does not replace the one that is valid today, it
says when it begins, and whoever has it is renewed: out of the lists of those who need the
next one, out of «Потребує уваги» and out of the reminders."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.athletes.models import Athlete
from app.modules.membership import portal, widgets
from app.modules.membership.jobs import daily_check
from app.modules.membership.models import Membership
from app.modules.membership.service import pick_current, standings
from tests.api.conftest_b import athlete, club
from tests.api.test_attention import _of
from tests.api.test_membership_money import API, _admin_ctx, _m, _pay, _plan, _text
from tests.conftest import Seed, club_day

TODAY = club_day()


def d(days: int) -> str:
    return (TODAY + timedelta(days=days)).isoformat()


def shown(days: int) -> str:
    return f"{TODAY + timedelta(days=days):%d.%m.%Y}"


def _tab(c: TestClient, tab: str, **extra: Any) -> dict[str, dict[str, Any]]:
    r = c.get(API, params={"tab": tab, **extra})
    assert r.status_code == 200, r.text
    return {x["athlete_id"]: x for x in r.json()}


@pytest.fixture
def ahead(admin_client: TestClient) -> dict[str, str]:
    """One person whose membership ends in three days and who has the next one, and one
    whose first membership begins next week."""
    home = club(admin_client, "Дім")
    plan = _plan(admin_client)
    a = athlete(admin_client, "Наперед", home)
    now = _m(admin_client, a, plan, start_date=d(-26), end_date=d(3))
    _pay(admin_client, now["id"], "1200")
    nxt = _m(admin_client, a, plan, start_date=d(4))
    b = athlete(admin_client, "Новачок", home)
    first = _m(admin_client, b, plan, start_date=d(7))
    return {"a": a, "now": now["id"], "next": nxt["id"], "b": b, "first": first["id"], "plan": plan}


def test_the_valid_one_stays_the_current_one(
    admin_client: TestClient, ahead: dict[str, str]
) -> None:
    rows = _tab(admin_client, "all")
    mine = rows[ahead["a"]]
    assert (mine["id"], mine["status"]) == (ahead["now"], "active")
    assert (mine["next_membership_id"], mine["next_start_date"]) == (ahead["next"], d(4))
    other = rows[ahead["b"]]
    assert (other["id"], other["status"], other["next_start_date"]) == (
        ahead["first"],
        "upcoming",
        None,
    )
    # Each membership by itself says what it is.
    assert admin_client.get(f"{API}/{ahead['now']}").json()["status"] == "expiring"
    assert admin_client.get(f"{API}/{ahead['next']}").json()["status"] == "upcoming"


def test_tabs_say_who_needs_the_next_one(admin_client: TestClient, ahead: dict[str, str]) -> None:
    assert _tab(admin_client, "expiring") == {}
    assert set(_tab(admin_client, "active")) == {ahead["a"]}
    assert set(_tab(admin_client, "upcoming")) == {ahead["a"], ahead["b"]}
    page = _text(admin_client.get("/membership?tab=upcoming").text)
    assert f"Почнеться {shown(7)}" in page and f"Наступний: з {shown(4)}" in page
    assert "data-renew" not in admin_client.get("/membership?tab=all").text


def test_an_expired_one_gives_way_to_the_next(admin_client: TestClient) -> None:
    home, plan = club(admin_client, "Дім"), _plan(admin_client)
    a = athlete(admin_client, "Перерва", home)
    _m(admin_client, a, plan, start_date=d(-40), end_date=d(-10))
    later = _m(admin_client, a, plan, start_date=d(40))
    soon = _m(admin_client, a, plan, start_date=d(5), end_date=d(34))
    row = _tab(admin_client, "all")[a]
    assert (row["id"], row["status"]) == (soon["id"], "upcoming")
    assert row["next_membership_id"] == later["id"]
    assert _tab(admin_client, "expired") == {}


def test_a_used_up_one_gives_way_to_the_next(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    plan = _plan(admin_client, "Вісім", sessions_count=8)
    a = athlete(admin_client, "Вичерпав", home)
    _m(admin_client, a, plan, start_date=d(-5), sessions_before=8)
    assert set(_tab(admin_client, "used_up")) == {a}
    nxt = _m(admin_client, a, plan, start_date=d(40))
    assert _tab(admin_client, "used_up") == {}
    row = _tab(admin_client, "upcoming")[a]
    assert (row["id"], row["status"], row["sessions_left"]) == (nxt["id"], "upcoming", 8)


def test_the_plan_filter_knows_a_renewal_to_another_plan(admin_client: TestClient) -> None:
    home, old, new = (
        club(admin_client, "Дім"),
        _plan(admin_client, "Старий"),
        _plan(admin_client, "Новий"),
    )
    a = athlete(admin_client, "Інший", home)
    _m(admin_client, a, old, start_date=d(-40), end_date=d(-1))
    _m(admin_client, a, new, start_date=d(2))
    assert _tab(admin_client, "expired", plan=old) == {}
    assert set(_tab(admin_client, "upcoming", plan=new)) == {a}


def test_no_reminders_and_no_attention_for_the_renewed(
    admin_client: TestClient, db: Session, ahead: dict[str, str]
) -> None:
    assert _of(admin_client, "membership.term") == []
    titles = {i["title"] for i in _of(admin_client, "membership.debt")}
    assert titles == {"Борг за наступний абонемент", "Борг за абонемент"}
    # The day the current one would be announced, and the day before the next one ends.
    assert daily_check(db, TODAY - timedelta(days=4)) == 0
    row = db.get(Membership, ahead["next"])
    assert row is not None
    assert daily_check(db, row.end_date - timedelta(days=7)) == 1


def test_the_reminder_rule_is_silent_until_the_last_one(
    db: Session, seed: Seed, ahead: dict[str, str]
) -> None:
    from app.modules.notifications import rules
    from app.modules.notifications.models import ReminderRule

    rule = ReminderRule(club_id=seed.club.id, kind="membership_expiring", days_before=3)

    def told(day: date) -> list[str]:
        found = rules._membership_expiring(db, rule, day, day + timedelta(days=3))
        return [i.entity_id for i in found]

    assert told(TODAY) == []
    row = db.get(Membership, ahead["next"])
    assert row is not None
    assert told(row.end_date - timedelta(days=3)) == [ahead["next"]]


def test_the_cabinet_says_both(db: Session, seed: Seed, ahead: dict[str, str]) -> None:
    from app.core.i18n import get_translator

    ctx, t = _admin_ctx(seed), get_translator("uk")
    who = db.get(Athlete, ahead["a"])
    assert who is not None
    card = portal.card(db, seed.club.id, who, TODAY)
    assert card is not None
    assert card["m"].id == ahead["now"] and card["next"].id == ahead["next"]
    assert card["debt_earlier"] == "" and card["debt_next"].replace("\xa0", " ") == "1 200 ₴"
    out = portal.out(card)
    assert out["status"] == "active" and out["next"] == {"plan": "Місячний", "starts_on": d(4)}
    new = db.get(Athlete, ahead["b"])
    assert new is not None
    card = portal.card(db, seed.club.id, new, TODAY)
    assert card is not None and card["status"] == "upcoming"
    lines = [x.text for x in portal.brief(db, ctx, new, card, t)]
    assert f"Абонемент почнеться {shown(7)}" in lines


def test_profile_widget_and_report(
    admin_client: TestClient, db: Session, seed: Seed, ahead: dict[str, str]
) -> None:
    page = admin_client.get(f"/athletes/{ahead['a']}").text
    assert f"Наступний абонемент: Місячний, з {shown(4)}" in page
    assert f"/membership/new?renew={ahead['next']}" in page
    assert f"Почнеться {shown(7)}" in admin_client.get(f"/athletes/{ahead['b']}").text
    tile = widgets.overview(db, _admin_ctx(seed))
    assert (tile["expiring"], tile["expired"]) == (0, 0)

    def rows(state: str) -> list[list[Any]]:
        body = {
            "dataset": "athletes",
            "filters": {"membership_state": state},
            "columns": ["last_name", "membership_status"],
        }
        r = admin_client.post("/api/v1/reports/run", json=body)
        return sorted(x["cells"] for x in r.json()["rows"])

    assert rows("upcoming") == [
        ["Наперед", "Активний"],
        ["Новачок", f"Почнеться {shown(7)}"],
    ]
    assert rows("active") == [["Наперед", "Активний"]] and rows("expiring") == []


def test_the_rule_by_itself(db: Session, seed: Seed, ahead: dict[str, str]) -> None:
    found = list(db.scalars(select(Membership)))
    now, coming = pick_current(found, TODAY)[ahead["a"]]
    assert now.id == ahead["now"] and [m.id for m in coming] == [ahead["next"]]
    # The day it begins it is the current one, with nobody doing anything.
    standing = standings(db, seed.club.id, found, TODAY + timedelta(days=4))[ahead["a"]]
    assert (standing.current.id, standing.next, standing.status) == (
        ahead["next"],
        None,
        "active",
    )


def test_a_debt_is_for_the_next_one_only_when_it_has_not_begun(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """Two that run at once: the one that began later is not «the next one»."""
    who = athlete(admin_client, "Дві секції", club(admin_client, "Дім"))
    plan = _plan(admin_client)
    year = _m(admin_client, who, plan, start_date=d(-100), end_date=d(200))
    _pay(admin_client, year["id"], "1200")
    _m(admin_client, who, plan, start_date=d(-10), confirm=True)
    titles = [i["title"] for i in _of(admin_client, "membership.debt")]
    assert titles == ["Борг за попередній абонемент"]
    person = db.get(Athlete, who)
    assert person is not None
    card = portal.card(db, seed.club.id, person, TODAY)
    assert card is not None and card["debt_next"] == "" and card["debt_earlier"]


def test_a_valid_one_takes_the_place_of_the_used_up_one(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    from app.modules.membership import service
    from app.modules.membership.domain import Status
    from app.modules.membership.trainings import Usage

    who = athlete(admin_client, "Вичерпаний", club(admin_client, "Дім"))
    plan = _plan(admin_client)
    long = _m(admin_client, who, plan, start_date=d(-30), end_date=d(60), sessions_total=1)
    short = _m(admin_client, who, plan, start_date=d(0), end_date=d(29), confirm=True)
    rows = list(db.scalars(select(Membership)))
    spent = {long["id"]: Usage(total=1, before=1, counted=True)}

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            service.trainings,
            "usage_of",
            lambda _s, _c, asked: {m.id: spent[m.id] for m in asked if m.id in spent},
        )
        now = standings(db, seed.club.id, rows, TODAY)[who]
    assert now.current.id == short["id"] and now.status == Status.ACTIVE
