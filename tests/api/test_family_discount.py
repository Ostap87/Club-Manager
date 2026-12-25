"""The discount of one family: a percent given by the staff to confirmed relatives, seen only
while the family has it, one discount at most, and never a changed price of what was issued."""

from __future__ import annotations

from datetime import date, timedelta
from itertools import count
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.models import AuditLog
from app.modules.membership.models import DiscountGroup, DiscountMember
from tests.api.conftest_b import club, disable_module, set_level
from tests.api.test_membership_discounts import API, csrf, issue, offer, plan_, rule_
from tests.api.test_portal import _invite, _join
from tests.conftest import Seed, club_day

NUMBERS = count(1)
TITLE = "Сімейна знижка"
ALONE = "membership.error.family_alone"


def person(client: TestClient, last: str, years: int, home: str | None = None) -> str:
    n = next(NUMBERS)
    body = {
        "last_name": last,
        "first_name": "Тест",
        "birth_date": date(club_day().year - years, 1, 1).isoformat(),
        "member_club": home,
        "disciplines": [],
        "parents": [],
        "emergency_name": "Контакт Тестовий",
        # Of their own: a shared phone of the parents would make a family by itself.
        "emergency_phone": f"+3806722{n:05d}",
    }
    r = client.post("/api/v1/athletes", json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def tie(client: TestClient, one: str, other: str, choice: str) -> str:
    """The staff writes down and confirms: ``other`` is ``choice`` to ``one``."""
    r = client.post(f"/api/v1/athletes/{one}/family", json={"other_id": other, "choice": choice})
    assert r.status_code in (200, 201), r.text
    rows = client.get(f"/api/v1/athletes/{one}/family").json()["relatives"]
    return str(next(x["id"] for x in rows if x["other_id"] == other))


def give(client: TestClient, athlete_id: str, percent: str, expect: int = 200) -> Any:
    r = client.put(f"{API}/discounts/family/{athlete_id}", json={"percent": percent})
    assert r.status_code == expect, r.text
    return r.json()


def take(client: TestClient, athlete_id: str, expect: int = 204) -> None:
    r = client.delete(f"{API}/discounts/family/{athlete_id}")
    assert r.status_code == expect, r.text


def percent(client: TestClient, athlete_id: str) -> str | None:
    r = client.get(f"{API}/discounts/family/{athlete_id}")
    assert r.status_code == 200, r.text
    found: str | None = r.json()["percent"]
    return found


class Pair:
    def __init__(self, admin: TestClient, seed: Seed) -> None:
        self.gym, self.mma = club(admin, "Зал"), club(admin, "ММА", [seed.coach.id])
        self.father = person(admin, "Батько", 40, self.gym)
        self.son = person(admin, "Син", 12, self.mma)
        self.stranger = person(admin, "Чужий", 30, self.mma)
        self.relation = tie(admin, self.father, self.son, "child")
        self.plan = plan_(admin, "1000")


@pytest.fixture
def pair(admin_client: TestClient, seed: Seed) -> Pair:
    return Pair(admin_client, seed)


def test_given_offered_kept_and_taken(pair: Pair, admin_client: TestClient) -> None:
    before = issue(admin_client, pair.son, pair.plan)
    assert offer(admin_client, pair.son, pair.plan) is None
    got = give(admin_client, pair.father, "12.5")
    assert got["percent"] == "12.50" and got["people"] == 2
    assert [p["athlete_id"] for p in got["others"]] == [pair.son]
    for one in (pair.father, pair.son):
        found = offer(admin_client, one, pair.plan)
        assert found is not None
        assert (found["name"], found["discount_amount"], found["price"]) == (
            TITLE,
            "125.00",
            "875.00",
        )
        assert found["people"] == 2 and found["basis"] == "family"
    assert offer(admin_client, pair.stranger, pair.plan) is None
    found = offer(admin_client, pair.father, pair.plan)
    assert found is not None
    sold = issue(admin_client, pair.father, pair.plan, discount_rule_id=found["rule_id"])
    assert (sold["price"], sold["discount_name"]) == ("875.00", TITLE)

    give(admin_client, pair.son, "50")
    assert percent(admin_client, pair.father) == "50.00"
    take(admin_client, pair.father)
    assert offer(admin_client, pair.son, pair.plan) is None
    # What was issued keeps its price, before the discount and with it.
    assert admin_client.get(f"{API}/{sold['id']}").json()["price"] == "875.00"
    assert admin_client.get(f"{API}/{before['id']}").json()["price"] == "1000.00"


def test_one_discount_the_larger(pair: Pair, admin_client: TestClient) -> None:
    rule = rule_(admin_client, value="10")
    # Confirmed relatives are a family for the rules of the club too.
    found = offer(admin_client, pair.son, pair.plan)
    assert found is not None and found["rule_id"] == rule["id"]
    give(admin_client, pair.son, "5")
    found = offer(admin_client, pair.son, pair.plan)
    assert found is not None and found["discount_amount"] == "100.00"
    give(admin_client, pair.son, "20")
    found = offer(admin_client, pair.son, pair.plan)
    assert found is not None and found["discount_amount"] == "200.00"


def test_it_ends_with_the_family(pair: Pair, admin_client: TestClient) -> None:
    give(admin_client, pair.son, "10")
    r = admin_client.delete(f"/api/v1/athletes/{pair.son}/family/{pair.relation}")
    assert r.status_code in (200, 204), r.text
    for one in (pair.father, pair.son):
        assert percent(admin_client, one) is None
        assert offer(admin_client, one, pair.plan) is None
    # A new relative brings nothing of the old family's back.
    tie(admin_client, pair.son, pair.stranger, "relative")
    assert percent(admin_client, pair.stranger) is None


def test_who_left_does_not_count(pair: Pair, admin_client: TestClient) -> None:
    give(admin_client, pair.son, "10")
    r = admin_client.patch(f"/api/v1/athletes/{pair.father}", json={"status": "left"})
    assert r.status_code == 200, r.text
    assert percent(admin_client, pair.son) is None
    assert offer(admin_client, pair.son, pair.plan) is None


def test_a_child_who_came_later_gets_it_from_the_staff(
    pair: Pair, admin_client: TestClient, db: Session
) -> None:
    give(admin_client, pair.son, "10")
    daughter = person(admin_client, "Донька", 9)
    assert percent(admin_client, daughter) is None
    tie(admin_client, pair.father, daughter, "child")
    # A relation gives no money: whoever may give the discount saves the percent again.
    assert percent(admin_client, daughter) is None
    assert offer(admin_client, daughter, pair.plan) is None
    for one in (daughter, pair.son):
        assert "data-family-partly" in admin_client.get(f"/athletes/{one}/family").text
    give(admin_client, daughter, "15")  # the same discount, now written for three
    assert "data-family-partly" not in admin_client.get(f"/athletes/{pair.son}/family").text
    db.expire_all()
    groups = db.scalars(select(DiscountGroup).where(DiscountGroup.deleted_at.is_(None))).all()
    assert [set(g.athlete_ids) for g in groups] == [{pair.father, pair.son, daughter}]


def test_a_family_that_split_keeps_apart(pair: Pair, admin_client: TestClient) -> None:
    """Two pairs once tied together: what is done to one does not touch the other."""
    one, two = person(admin_client, "Перший", 35), person(admin_client, "Другий", 33)
    tie(admin_client, one, two, "relative")
    bridge = tie(admin_client, pair.father, one, "relative")
    give(admin_client, pair.son, "10")
    admin_client.delete(f"/api/v1/athletes/{one}/family/{bridge}")
    assert percent(admin_client, two) == percent(admin_client, pair.son) == "10.00"
    give(admin_client, one, "30")
    assert (percent(admin_client, two), percent(admin_client, pair.son)) == ("30.00", "10.00")
    take(admin_client, pair.father)
    assert (percent(admin_client, two), percent(admin_client, pair.son)) == ("30.00", None)


@pytest.mark.parametrize("bad", ["", "0", "-5", "100.01", "abc", "NaN", "1e400"])
def test_a_wrong_percent(pair: Pair, admin_client: TestClient, bad: str) -> None:
    assert "percent" in str(give(admin_client, pair.son, bad, 422))
    assert percent(admin_client, pair.son) is None


def test_no_family_no_discount(pair: Pair, admin_client: TestClient) -> None:
    assert ALONE in str(give(admin_client, pair.stranger, "10", 422))
    give(admin_client, "0" * 26, "10", 404)


def test_who_may_give(
    pair: Pair, admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    url = f"/athletes/{pair.son}/family"
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "membership", "read")
    give(coach_client, pair.son, "10", 403)
    take(coach_client, pair.son, 403)
    page = coach_client.get(url)
    assert page.status_code == 200
    assert "data-family-discount" not in page.text  # no discount and no right: not a word
    set_level(admin_client, seed, "membership", "propose")
    give(coach_client, pair.son, "10", 403)
    set_level(admin_client, seed, "membership", "write")
    give(coach_client, pair.father, "10", 404)  # not an athlete of this coach
    got = give(coach_client, pair.son, "10")
    # The father trains elsewhere: a number, not a name.
    assert got["people"] == 2 and got["others"] == []
    assert percent(admin_client, pair.father) == "10.00"
    page = coach_client.get(url)
    assert "data-family-discount" in page.text
    set_level(admin_client, seed, "membership", "none")
    r = coach_client.get(f"{API}/discounts/family/{pair.son}")
    assert r.status_code == 403
    page = coach_client.get(url)
    assert page.status_code == 200 and "data-family-discount" not in page.text


def test_pages_of_the_staff(pair: Pair, admin_client: TestClient) -> None:
    url = f"/athletes/{pair.son}/family"
    assert "data-family-discount" in admin_client.get(url).text
    assert "data-family-discount" not in admin_client.get(f"/athletes/{pair.stranger}/family").text
    profile = f"/athletes/{pair.son}"
    assert TITLE not in admin_client.get(profile, params={"tab": "training"}).text
    token = csrf(admin_client, url)
    post = f"/membership/family-discount/{pair.son}"
    r = admin_client.post(post, data={"csrf_token": token, "percent": "500"})
    assert "Більше 0 і не більше 100" in r.text
    r = admin_client.post(post, data={"csrf_token": token, "percent": "7,5"})
    assert "Знижку родини збережено" in r.text and "7,5\u00a0%" in r.text
    shown = admin_client.get(profile, params={"tab": "training"}).text
    assert TITLE in shown and "7,5\u00a0%" in shown
    assert (
        TITLE not in admin_client.get(f"/athletes/{pair.stranger}", params={"tab": "training"}).text
    )
    settings = admin_client.get("/admin/membership-discounts").text
    assert "data-given" in settings
    r = admin_client.post(post + "/delete", data={"csrf_token": token})
    assert "Знижку родини прибрано" in r.text
    assert "data-given" not in admin_client.get("/admin/membership-discounts").text


def test_the_group_of_a_discount_is_not_edited_by_hand(
    pair: Pair, admin_client: TestClient, db: Session
) -> None:
    give(admin_client, pair.son, "10")
    group = db.scalars(select(DiscountGroup)).one()
    assert admin_client.get(f"{API}/discounts/groups").json() == []
    body = {"name": "Х", "basis": "group", "athlete_ids": [pair.son, pair.stranger]}
    r = admin_client.put(f"{API}/discounts/groups/{group.id}", json=body)
    assert r.status_code == 404
    r = admin_client.get(f"/admin/membership-discounts/groups/{group.id}")
    assert r.status_code == 200 and "data-given" in r.text
    # Nor does it make its people a family.
    admin_client.delete(f"/api/v1/athletes/{pair.son}/family/{pair.relation}")
    assert admin_client.get(f"{API}/discounts/families").json() == []


def test_the_cabinet(pair: Pair, app: FastAPI, admin_client: TestClient) -> None:
    clients = {
        pid: _join(app, _invite(admin_client, pid, rel)["url"], name, name.title())
        for pid, rel, name in (
            (pair.father, "self", "dad"),
            (pair.son, "parent", "mum"),
            (pair.stranger, "self", "other"),
        )
    }

    def shown(pid: str) -> bool:
        page = clients[pid].get("/my/payment", params={"a": pid})
        assert page.status_code == 200
        assert (TITLE in page.text) == ("data-portal-family-discount" in page.text)
        return TITLE in page.text

    assert not any(shown(pid) for pid in clients)
    give(admin_client, pair.son, "10")
    assert [shown(pid) for pid in clients] == [True, True, False]
    r = clients[pair.father].put(f"{API}/discounts/family/{pair.father}", json={"percent": "90"})
    assert r.status_code == 403
    admin_client.delete(f"/api/v1/athletes/{pair.son}/family/{pair.relation}")
    assert not any(shown(pid) for pid in clients)


def test_a_minor_whose_parents_pay_is_not_told_the_discount(
    pair: Pair, app: FastAPI, admin_client: TestClient
) -> None:
    who = person(admin_client, "Підліток", 15, pair.mma)
    tie(admin_client, pair.father, who, "child")
    give(admin_client, who, "10")
    teen = _join(app, _invite(admin_client, who, "self")["url"], "teen", "Teen")
    assert "data-portal-family-discount" in teen.get("/my/payment", params={"a": who}).text
    _join(app, _invite(admin_client, who, "parent")["url"], "mum", "Mum")
    page = teen.get("/my/payment", params={"a": who}).text  # the same rule as for the debt
    assert "data-portal-family-discount" not in page and "data-parents-pay" in page
    cards = teen.get(f"/api/v1/my/athletes/{who}/cards/payment").json()
    assert [c["data"] for c in cards if c["key"] == "family_discount"] == [{"parents_pay": True}]


def test_the_change_log(pair: Pair, admin_client: TestClient, db: Session) -> None:
    give(admin_client, pair.son, "10")
    give(admin_client, pair.son, "10")  # the same again: no entry
    give(admin_client, pair.son, "20")
    take(admin_client, pair.son)
    db.expire_all()
    group = db.scalars(select(DiscountGroup)).one()
    rows = db.scalars(select(AuditLog).where(AuditLog.entity_id == group.id)).all()
    assert len(rows) == 3
    assert db.scalars(select(DiscountMember)).all()
    page = admin_client.get("/admin/audit", params={"entity_type": "membership_discount_group"})
    assert page.status_code == 200 and TITLE in page.text
    assert "Батько" in page.text and "Син" in page.text  # whose discount it is


def test_off_with_the_modules(pair: Pair, admin_client: TestClient) -> None:
    give(admin_client, pair.son, "10")
    disable_module(admin_client, "family")
    assert percent(admin_client, pair.son) is None
    assert offer(admin_client, pair.son, pair.plan) is None


def _status(client: TestClient, athlete_id: str, status: str) -> None:
    r = client.patch(f"/api/v1/athletes/{athlete_id}", json={"status": status})
    assert r.status_code == 200, r.text


def test_a_removed_one_does_not_come_back_with_those_who_left(
    pair: Pair, admin_client: TestClient
) -> None:
    two = [person(admin_client, "Донька", 9), person(admin_client, "Менший", 7)]
    for child in two:
        tie(admin_client, pair.father, child, "child")
    give(admin_client, pair.son, "30")
    for child in two:
        _status(admin_client, child, "left")
    take(admin_client, pair.father)
    for child in two:
        _status(admin_client, child, "active")
    assert percent(admin_client, pair.father) is None


def test_the_way_to_the_form(
    pair: Pair, admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    """A coach who may correct memberships but not the athletes' cards finds the page."""
    link = f'href="/athletes/{pair.son}/family"'
    profile = f"/athletes/{pair.son}"
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "membership", "read")
    assert link not in coach_client.get(profile, params={"tab": "contact"}).text
    set_level(admin_client, seed, "membership", "write")
    assert link in coach_client.get(profile, params={"tab": "contact"}).text


def test_the_settings_say_which_one_does_not_hold(pair: Pair, admin_client: TestClient) -> None:
    give(admin_client, pair.son, "10")
    page = "/admin/membership-discounts"
    assert "data-idle" not in admin_client.get(page).text
    _status(admin_client, pair.father, "left")
    assert "data-idle" in admin_client.get(page).text


def test_a_coach_gives_changes_and_takes(
    pair: Pair, admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    """Whoever may give it may take it, also from a part of those who had it."""
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "membership", "write")
    one, two = person(admin_client, "Перший", 35), person(admin_client, "Другий", 33)
    tie(admin_client, one, two, "relative")
    bridge = tie(admin_client, pair.father, one, "relative")
    give(coach_client, pair.son, "20")
    admin_client.delete(f"/api/v1/athletes/{one}/family/{bridge}")
    give(coach_client, pair.son, "25")
    assert (percent(admin_client, pair.father), percent(admin_client, two)) == ("25.00", "20.00")
    url = f"/athletes/{pair.son}/family"
    post = f"/membership/family-discount/{pair.son}/delete"
    r = coach_client.post(post, data={"csrf_token": csrf(coach_client, url)})
    assert r.status_code == 200 and "Знижку родини прибрано" in r.text
    assert (percent(admin_client, pair.father), percent(admin_client, two)) == (None, "20.00")
    give(coach_client, pair.son, "10")
    take(coach_client, pair.son)
    assert offer(admin_client, pair.father, pair.plan) is None


def test_the_last_decision_counts(pair: Pair, admin_client: TestClient) -> None:
    """An older one does not wake up when people are tied again, nor from the settings."""
    mother = person(admin_client, "Мати", 38)
    give(admin_client, pair.son, "30")
    admin_client.delete(f"/api/v1/athletes/{pair.son}/family/{pair.relation}")
    tie(admin_client, pair.son, mother, "mother")
    give(admin_client, pair.son, "10")
    tie(admin_client, pair.father, pair.son, "child")
    assert percent(admin_client, pair.son) == percent(admin_client, mother) == "10.00"
    found = offer(admin_client, pair.son, pair.plan)
    assert found is not None and (found["discount_amount"], found["people"]) == ("100.00", 2)
    page = "/admin/membership-discounts"
    assert admin_client.get(page).text.count("/delete") >= 2
    give(admin_client, pair.father, "15")
    everybody = (pair.father, pair.son, mother)
    assert {percent(admin_client, one) for one in everybody} == {"15.00"}
    html = admin_client.get(page).text
    assert "data-idle" not in html and "15\u00a0%" in html
    # The administrator takes away the one in force: none of the earlier ones comes back.
    given = html[html.index("data-given") :]
    delete = given[given.index('action="') + 8 :].partition('"')[0]
    r = admin_client.post(delete, data={"csrf_token": csrf(admin_client, page)})
    assert r.status_code == 200 and "data-given" not in r.text
    assert {percent(admin_client, one) for one in everybody} == {None}


def test_the_field_takes_a_comma(pair: Pair, admin_client: TestClient) -> None:
    give(admin_client, pair.son, "12,5")
    html = admin_client.get(f"/athletes/{pair.son}/family").text
    field = html[html.index('id="family-percent"') :].partition(">")[0]
    assert 'type="text"' in field and 'value="12,5"' in field


def _reads(client: TestClient, ids: list[str]) -> tuple[int, dict[str, Any]]:
    """The preview of the renewal of these memberships, and how many queries of the
    discounts it took: the groups, the relations."""
    seen: list[str] = []

    def watch(_c: Any, _cur: Any, statement: str, *_a: Any) -> None:
        if "FROM membership_discount_group" in statement or "FROM family_relation" in statement:
            seen.append(statement)

    engine = get_db().engine
    event.listen(engine, "before_cursor_execute", watch)
    try:
        r = client.post(f"{API}/renewals/preview", json={"membership_ids": ids})
    finally:
        event.remove(engine, "before_cursor_execute", watch)
    assert r.status_code == 200, r.text
    return len(seen), r.json()


def test_many_renewed_at_once(pair: Pair, admin_client: TestClient) -> None:
    """The family is offered its discount there too, and is looked for once for everybody."""
    give(admin_client, pair.son, "10")
    others = [person(admin_client, f"Інший{i}", 30, pair.gym) for i in range(6)]
    days = {
        "start_date": (club_day() - timedelta(days=26)).isoformat(),
        "end_date": (club_day() + timedelta(days=3)).isoformat(),
    }
    ids = {
        who: issue(admin_client, who, pair.plan, **days)["id"]
        for who in (pair.father, pair.son, *others)
    }
    few, _ = _reads(admin_client, [ids[pair.father], ids[pair.son]])
    many, seen = _reads(admin_client, list(ids.values()))
    assert 0 < few == many
    prices = {row["athlete_id"]: (row["price"], row["discount_name"] or "") for row in seen["rows"]}
    assert prices[pair.father] == prices[pair.son] == ("900.00", TITLE)
    assert {prices[who] for who in others} == {("1000.00", "")}
    rows = [{"membership_id": r["membership_id"], "token": r["token"]} for r in seen["rows"]]
    r = admin_client.post(f"{API}/renewals", json={"rows": rows})
    assert r.is_success, r.text
    sold = admin_client.get(f"{API}/athletes/{pair.son}").json()
    assert sorted(m["price"] for m in sold) == ["1000.00", "900.00"]  # the old one, the next
