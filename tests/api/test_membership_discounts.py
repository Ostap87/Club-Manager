"""Family and group discounts: who gets the offer, one largest discount, the snapshot in
the membership, debts and summaries by the total, rights and the settings page."""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal
from itertools import count
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import AuditLog
from app.modules.membership.models import DiscountMember, Membership
from app.modules.portal.models import PortalLink
from tests.api.conftest_b import club, disable_module, set_level
from tests.conftest import Seed, club_day

TODAY = club_day()
API = "/api/v1/membership"
MOTHER = {"name": "Мати Тестова", "relation": "mother", "phone": "+380670000001"}
PHONES = count(1)
STRANGER = {"name": "Мати Інша", "relation": "mother", "phone": "+380670000002"}


def person(client: TestClient, last: str, home: str | None = None, *parents: dict[str, Any]) -> str:
    body = {
        "last_name": last,
        "first_name": "Тест",
        "birth_date": date(2014, 5, 5).isoformat(),
        "member_club": home,
        "disciplines": [],
        "parents": list(parents),
        "emergency_name": "Контакт Тестовий",
        # A minor's emergency contact becomes a parent when none is given: never shared.
        "emergency_phone": f"+3806711{next(PHONES):05d}",
    }
    r = client.post("/api/v1/athletes", json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def plan_(client: TestClient, price: str = "1200", **extra: Any) -> str:
    body = {"name": "Місячний", "price": price, "duration_months": 1, **extra}
    r = client.post(f"{API}/plans", json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def rule_(client: TestClient, **extra: Any) -> dict[str, Any]:
    body = {"name": "Друга дитина", "value": "10", **extra}
    r = client.post(f"{API}/discounts/rules", json=body)
    assert r.status_code == 201, r.text
    return dict(r.json())


def offer(client: TestClient, athlete_id: str, plan: str, **extra: Any) -> dict[str, Any] | None:
    r = client.get(
        f"{API}/discounts/offer", params={"athlete_id": athlete_id, "plan_id": plan, **extra}
    )
    assert r.status_code == 200, r.text
    got: dict[str, Any] | None = r.json()
    return got


def issue(client: TestClient, athlete_id: str, plan: str, **extra: Any) -> dict[str, Any]:
    r = client.post(API, json={"athlete_id": athlete_id, "plan_id": plan, **extra})
    assert r.status_code == 201, r.text
    return dict(r.json())


def csrf(client: TestClient, url: str = "/membership/new") -> str:
    found = re.search(r'name="csrf_token" value="([^"]+)"', client.get(url).text)
    assert found
    return found.group(1)


# ---- acceptance -----------------------------------------------------------------------------


def test_the_second_child_gets_the_offer_and_a_stranger_does_not(admin_client: TestClient) -> None:
    first = person(admin_client, "Перша", None, MOTHER)
    second = person(admin_client, "Друга", None, MOTHER)
    stranger = person(admin_client, "Чужа", None, STRANGER)
    plan = plan_(admin_client)
    rule = rule_(admin_client)
    issue(admin_client, first, plan)

    got = offer(admin_client, second, plan)
    assert got is not None
    assert (got["base_price"], got["discount_amount"], got["price"]) == (
        "1200.00",
        "120.00",
        "1080.00",
    )
    assert got["people"] == 2 and [o["athlete_id"] for o in got["others"]] == [first]
    assert offer(admin_client, stranger, plan) is None

    # The form puts the discount in and shows the calculation.
    page = admin_client.get("/membership/new", params={"athlete": second}).text
    box = re.search(r'<input[^>]*name="discount_rule_id"[^>]*>', page)
    assert box and "checked" in box.group(0) and rule["id"] in box.group(0)
    assert "data-discount-calc" in page
    page = admin_client.get("/membership/new", params={"athlete": stranger}).text
    assert "data-discount-offer" not in page

    m = issue(admin_client, second, plan, discount_rule_id=rule["id"])
    assert (m["base_price"], m["discount_amount"], m["price"], m["debt"]) == (
        "1200.00",
        "120.00",
        "1080.00",
        "1080.00",
    )
    assert (m["discount_name"], m["discount_percent"], m["discount_people"]) == (
        "Друга дитина",
        "10.00",
        2,
    )
    r = admin_client.post(
        API, json={"athlete_id": stranger, "plan_id": plan, "discount_rule_id": rule["id"]}
    )
    assert r.status_code == 422
    assert r.json()["errors"] == {"discount_rule_id": "membership.error.discount_changed"}


def test_a_changed_rule_touches_no_issued_membership(admin_client: TestClient) -> None:
    person(admin_client, "Перша", None, MOTHER)
    second = person(admin_client, "Друга", None, MOTHER)
    plan = plan_(admin_client)
    rule = rule_(admin_client)
    m = issue(admin_client, second, plan, discount_rule_id=rule["id"])
    money = ("price", "base_price", "discount_amount", "discount_name", "discount_percent", "debt")

    def now() -> dict[str, Any]:
        got = admin_client.get(f"{API}/{m['id']}").json()
        return {k: got[k] for k in money}

    was = now()
    url = f"{API}/discounts/rules/{rule['id']}"
    r = admin_client.put(url, json={"name": "Інша", "value": "50"})
    assert r.status_code == 200, r.text
    assert now() == was
    # Neither does a correction of something else, nor a new price of the plan.
    admin_client.patch(
        f"{API}/plans/{plan}", json={"name": "Місячний", "price": "2000", "duration_months": 1}
    )
    r = admin_client.patch(f"{API}/{m['id']}", json={"note": "Нотатка"})
    assert r.status_code == 200 and now() == was
    assert admin_client.delete(url).status_code == 204
    assert now() == was
    assert offer(admin_client, second, plan) is None


# ---- which discount -------------------------------------------------------------------------


def test_only_the_largest_discount_applies(admin_client: TestClient) -> None:
    a = person(admin_client, "Перша", None, MOTHER)
    person(admin_client, "Друга", None, MOTHER)
    plan = plan_(admin_client)
    rule_(admin_client, name="Десять", value="10")
    rule_(admin_client, name="Сто", kind="amount", value="100")
    rule_(admin_client, name="Троє", value="90", min_people=3)
    got = offer(admin_client, a, plan)
    assert got and (got["name"], got["discount_amount"]) == ("Десять", "120.00")
    # On a smaller price the fixed sum is larger.
    got = offer(admin_client, a, plan, base_price="500")
    assert got and (got["name"], got["discount_amount"], got["percent"]) == ("Сто", "100.00", None)
    got = offer(admin_client, a, plan, base_price="60")
    assert got and (got["discount_amount"], got["price"]) == ("60.00", "0.00")
    assert offer(admin_client, a, plan, base_price="0") is None


def test_rule_limits_plan_period_switch_and_currency(admin_client: TestClient) -> None:
    a = person(admin_client, "Перша", None, MOTHER)
    person(admin_client, "Друга", None, MOTHER)
    plan, other = plan_(admin_client), plan_(admin_client, name="Інший")
    euro = plan_(admin_client, name="Євро", currency="EUR")
    first, last = TODAY + timedelta(days=1), TODAY + timedelta(days=5)
    rule = rule_(
        admin_client, plan_ids=[plan], starts_on=first.isoformat(), ends_on=last.isoformat()
    )
    for day, fits in ((TODAY, False), (first, True), (last, True), (last + timedelta(1), False)):
        got = offer(admin_client, a, plan, start_date=day.isoformat())
        assert (got is not None) is fits, day
    assert offer(admin_client, a, other, start_date=first.isoformat()) is None
    # Its plan deleted: the rule does not become one for every plan.
    assert admin_client.delete(f"{API}/plans/{plan}").status_code == 204
    assert offer(admin_client, a, other, start_date=first.isoformat()) is None

    url = f"{API}/discounts/rules/{rule['id']}"
    body = {"name": "Сума", "kind": "amount", "value": "100"}
    assert admin_client.put(url, json=body).status_code == 200
    assert offer(admin_client, a, other) is not None
    assert offer(admin_client, a, euro) is None  # a sum in hryvnias off a price in euros
    assert admin_client.put(url, json={**body, "is_active": False}).status_code == 200
    assert offer(admin_client, a, other) is None


@pytest.mark.parametrize(
    ("bad", "field"),
    [
        ({"value": "0"}, "value"),
        ({"value": "100.01"}, "value"),
        ({"kind": "amount", "value": "-1"}, "value"),
        ({"min_people": 1}, "min_people"),
        ({"plan_ids": ["nope"]}, "plan_ids"),
        ({"starts_on": "2026-02-01", "ends_on": "2026-01-01"}, "ends_on"),
        ({"currency": "x"}, "currency"),
        ({"kind": "amount", "currency": "EUR", "plan_ids": ["own"]}, "plan_ids"),
        ({"name": " "}, "name"),
    ],
)
def test_a_wrong_rule_is_refused(admin_client: TestClient, bad: dict[str, Any], field: str) -> None:
    if bad.get("plan_ids") == ["own"]:
        bad = {**bad, "plan_ids": [plan_(admin_client)]}
    r = admin_client.post(f"{API}/discounts/rules", json={"name": "X", "value": "10", **bad})
    assert r.status_code == 422 and list(r.json()["errors"]) == [field]


# ---- who is a family ------------------------------------------------------------------------


def test_what_ties_a_family(admin_client: TestClient, db: Session, seed: Seed) -> None:
    plan = plan_(admin_client)
    rule_(admin_client)
    mail = {"name": "Батько", "relation": "father", "email": "tato@example.com"}
    mail["phone"] = "+380670000003"
    a = person(admin_client, "А", None, mail)
    person(admin_client, "Б", None, {**mail, "email": "Tato@Example.com", "phone": "+380670000004"})
    assert offer(admin_client, a, plan) is not None
    # The same name with another phone is no tie.
    c = person(admin_client, "В", None, MOTHER)
    person(admin_client, "Г", None, {**MOTHER, "phone": "+380670000009"})
    assert offer(admin_client, c, plan) is None
    # One cabinet account linked to two athletes is.
    d, e = person(admin_client, "Ґ"), person(admin_client, "Д")
    assert offer(admin_client, d, plan) is None
    for athlete_id in (d, e):
        db.add(
            PortalLink(
                club_id=seed.club.id,
                user_id=seed.coach.id,
                athlete_id=athlete_id,
                relation="parent",
            )
        )
    db.commit()
    assert offer(admin_client, d, plan) is not None
    disable_module(admin_client, "portal")
    assert offer(admin_client, d, plan) is None


def test_who_left_or_was_deleted_does_not_count(admin_client: TestClient) -> None:
    plan = plan_(admin_client)
    rule_(admin_client)
    a = person(admin_client, "Перша", None, MOTHER)
    b = person(admin_client, "Друга", None, MOTHER)
    assert offer(admin_client, a, plan) is not None
    r = admin_client.patch(f"/api/v1/athletes/{b}", json={"status": "left"})
    assert r.status_code == 200, r.text
    assert offer(admin_client, a, plan) is None


def test_people_joined_by_hand(admin_client: TestClient, db: Session) -> None:
    plan = plan_(admin_client)
    family = rule_(admin_client, name="Родина", value="10")
    rule_(admin_client, name="Група", basis="group", min_people=3, value="20")
    a, b, c = (person(admin_client, n) for n in ("Аа", "Бб", "Вв"))
    url = f"{API}/discounts/groups"
    r = admin_client.post(url, json={"name": "Самі", "athlete_ids": [a, a]})
    assert r.status_code == 422
    r = admin_client.post(url, json={"name": "Коваленки", "athlete_ids": [a, b]})
    assert r.status_code == 201, r.text
    joined = r.json()
    got = offer(admin_client, a, plan)
    assert got and got["rule_id"] == family["id"]
    r = admin_client.post(url, json={"name": "Друзі", "basis": "group", "athlete_ids": [a, b, c]})
    assert r.status_code == 201, r.text
    got = offer(admin_client, a, plan)
    assert got and (got["name"], got["people"]) == ("Група", 3)
    # A group is not a family: the third one gets only the group's discount.
    friends = r.json()["id"]
    r = admin_client.put(
        f"{url}/{friends}", json={"name": "Друзі", "basis": "group", "athlete_ids": [b, c]}
    )
    assert [m["athlete_id"] for m in r.json()["members"]] == [b, c]
    assert offer(admin_client, c, plan) is None
    assert admin_client.delete(f"{url}/{joined['id']}").status_code == 204
    assert offer(admin_client, a, plan) is None
    logged = set(
        db.scalars(select(AuditLog.entity_type).where(AuditLog.entity_type.like("%discount%")))
    )
    assert logged == {
        "membership_discount_rule",
        "membership_discount_group",
        "membership_discount_member",
    }
    assert db.scalars(select(DiscountMember).where(DiscountMember.deleted_at.is_not(None))).all()


def test_the_change_log_says_where_a_person_was_joined(
    admin_client: TestClient, db: Session
) -> None:
    a, b, c = (person(admin_client, n) for n in ("Перша", "Друга", "Третя"))
    body = {"name": "Двоюрідні", "athlete_ids": [a, b]}
    r = admin_client.post(f"{API}/discounts/groups", json=body)
    assert r.status_code == 201, r.text
    group = r.json()["id"]
    body["athlete_ids"] = [b, c]
    assert admin_client.put(f"{API}/discounts/groups/{group}", json=body).status_code == 200
    kind = "membership_discount_member"
    created = [
        row.changes["group_id"]
        for row in db.scalars(select(AuditLog).where(AuditLog.entity_type == kind))
        if "group_id" in row.changes
    ]
    assert created == [[None, group]] * 3
    log = admin_client.get("/admin/audit", params={"entity_type": kind}).text
    for name in ("Перша", "Друга", "Третя"):
        assert re.search(rf"{name} Тест · Двоюрідні", log), name


# ---- the form -------------------------------------------------------------------------------


def test_the_form_applies_declines_and_never_surprises(
    admin_client: TestClient, db: Session
) -> None:
    first = person(admin_client, "Перша", None, MOTHER)
    second = person(admin_client, "Друга", None, MOTHER)
    plan = plan_(admin_client)
    rule = rule_(admin_client)
    form = {
        "csrf_token": csrf(admin_client),
        "athlete_id": second,
        "plan_id": plan,
        "start_date": TODAY.isoformat(),
        "price": "1000",
    }

    def send(**extra: str) -> Any:
        return admin_client.post("/membership/new", data=form | extra, follow_redirects=False)

    def last() -> Membership:
        db.expire_all()
        m = db.scalars(select(Membership).order_by(Membership.created_at.desc())).first()
        assert m is not None
        return m

    # Sent before the offer was shown (a slow connection): shown now, nothing saved.
    r = send(discount_seen="")
    assert r.status_code == 422 and "data-discount-offer" in r.text
    assert "Знижка змінилася" in r.text
    assert db.scalars(select(Membership)).all() == []
    # Another sum than the one that was shown.
    token = f"{second}:{rule['id']}"
    seen = {"discount_seen": token, "discount_rule_id": rule["id"]}
    r = send(**seen, discount_amount="120.00")
    assert r.status_code == 422 and db.scalars(select(Membership)).all() == []
    r = send(**seen, discount_amount="100.00")
    assert r.status_code == 303
    assert (last().base_price, last().price) == (Decimal("1000"), Decimal("900"))
    page = admin_client.get(r.headers["location"]).text
    assert "data-discount-stored" in page
    # Unticked: refused by the person. (Another month: a second membership for the same
    # days is asked about, which is not what this test is for.)
    later = (TODAY + timedelta(days=62)).isoformat()
    r = send(discount_seen=token, discount_amount="100.00", start_date=later)
    assert r.status_code == 303
    assert (last().price, last().discount_amount, last().discount_name) == (Decimal(1000), 0, None)
    # Another error on the form keeps the refusal.
    r = send(discount_seen=token, end_date="2000-01-01")
    assert r.status_code == 422
    box = re.search(r'<input[^>]*name="discount_rule_id"[^>]*>', r.text)
    assert box and "checked" not in box.group(0)
    # A refusal for one child is no refusal for another.
    issued = len(db.scalars(select(Membership)).all())
    r = send(athlete_id=first, discount_seen=token, discount_amount="100.00")
    assert r.status_code == 422 and len(db.scalars(select(Membership)).all()) == issued
    box = re.search(r'<input[^>]*name="discount_rule_id"[^>]*>', r.text)
    assert box and "checked" in box.group(0)
    r = send(**seen, price="-5")
    assert r.status_code == 422 and 'id="price-error"' in r.text


def test_the_offer_follows_the_form(admin_client: TestClient) -> None:
    first = person(admin_client, "Перша", None, MOTHER)
    second = person(admin_client, "Друга", None, MOTHER)
    plan = plan_(admin_client)
    rule = rule_(admin_client)
    url = "/membership/discount-offer"
    query = {"athlete_id": second, "plan_id": plan, "price": "500"}
    assert 'value="50.00"' in admin_client.get(url, params=query).text
    seen = {**query, "discount_seen": f"{second}:{rule['id']}"}
    declined = admin_client.get(url, params=seen).text
    assert "data-discount-offer" in declined and "checked" not in declined
    assert "checked" in admin_client.get(url, params={**seen, "athlete_id": first}).text
    # No offer for a moment (the price is being retyped): the refusal is remembered.
    refused = {"discount_seen": "", "discount_refused": seen["discount_seen"]}
    gone = admin_client.get(url, params={**seen, "price": "0"}).text
    assert "data-discount-offer" not in gone and seen["discount_seen"] in gone
    back = admin_client.get(url, params={**query, **refused}).text
    assert "data-discount-offer" in back and "checked" not in back
    assert "checked" in admin_client.get(url, params={**query, **refused, "athlete_id": first}).text
    for broken in ({"athlete_id": ""}, {"athlete_id": "x"}, {"price": "abc"}, {"price": "-1"}):
        r = admin_client.get(url, params={**query, **broken})
        assert r.status_code == 200 and "data-discount-offer" not in r.text


def test_correcting_a_discounted_membership(admin_client: TestClient) -> None:
    person(admin_client, "Перша", None, MOTHER)
    second = person(admin_client, "Друга", None, MOTHER)
    plan = plan_(admin_client)
    rule = rule_(admin_client)
    m = issue(admin_client, second, plan, discount_rule_id=rule["id"])
    url = f"{API}/{m['id']}"
    # The rule changes; a corrected base still goes by the percent of the membership.
    admin_client.put(f"{API}/discounts/rules/{rule['id']}", json={"name": "Інша", "value": "50"})
    got = admin_client.patch(url, json={"base_price": "1000"}).json()
    assert (got["price"], got["discount_amount"], got["discount_name"]) == (
        "900.00",
        "100.00",
        "Друга дитина",
    )
    # ``price`` alone is the total: another one is refused, the same one changes nothing.
    r = admin_client.patch(url, json={"price": "700"})
    assert r.json()["errors"] == {"price": "membership.error.price_is_total"}
    assert admin_client.patch(url, json={"price": "900"}).json()["base_price"] == "1000.00"
    r = admin_client.patch(url, json={"discount_rule_id": rule["id"]})
    assert r.json()["errors"] == {"discount_rule_id": "membership.error.discount_only_new"}
    # The page corrects the base and takes the discount away.
    form = {"csrf_token": csrf(admin_client), "plan_id": plan, "start_date": m["start_date"]}
    form["was"] = admin_client.get(url).json()["seen"]
    page = admin_client.get(f"/membership/{m['id']}").text
    assert 'name="base_price"' in page and 'name="discount_remove"' in page
    r = admin_client.post(
        f"/membership/{m['id']}",
        data={**form, "base_price": "1000", "discount_remove": "true"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    got = admin_client.get(url).json()
    assert (got["price"], got["base_price"], got["discount_amount"], got["discount_name"]) == (
        "1000.00",
        "1000.00",
        "0.00",
        None,
    )
    assert admin_client.patch(url, json={"price": "700"}).json()["base_price"] == "700.00"


@pytest.mark.parametrize(
    ("rule", "typo"),
    [({"kind": "amount", "value": "100"}, "12"), ({"value": "10"}, "0")],
    ids=["sum", "percent"],
)
def test_a_typo_in_the_base_does_not_eat_the_discount(
    admin_client: TestClient, rule: dict[str, Any], typo: str
) -> None:
    person(admin_client, "Перша", None, MOTHER)
    second = person(admin_client, "Друга", None, MOTHER)
    given = rule_(admin_client, **rule)
    m = issue(admin_client, second, plan_(admin_client), discount_rule_id=given["id"])
    page = admin_client.get(f"/membership/{m['id']}").text
    assert ("сума знижки з цього" in page) == (rule.get("kind") == "amount")
    assert ("відсоток знижки з цього" in page) == (rule.get("kind") != "amount")
    r = admin_client.patch(f"{API}/{m['id']}", json={"base_price": typo})
    assert r.status_code == 422
    assert r.json()["errors"] == {"base_price": "membership.error.base_too_low"}
    assert admin_client.get(f"{API}/{m['id']}").json()["price"] == m["price"]
    r = admin_client.patch(f"{API}/{m['id']}", json={"base_price": typo, "discount_rule_id": None})
    assert r.status_code == 200 and Decimal(r.json()["price"]) == Decimal(typo)


def test_create_refuses_a_total_with_a_discount(admin_client: TestClient) -> None:
    person(admin_client, "Перша", None, MOTHER)
    second = person(admin_client, "Друга", None, MOTHER)
    plan = plan_(admin_client)
    rule = rule_(admin_client)
    body = {"athlete_id": second, "plan_id": plan, "discount_rule_id": rule["id"]}
    r = admin_client.post(API, json={**body, "price": "1080"})
    assert r.json()["errors"] == {"price": "membership.error.price_is_total"}
    m = issue(admin_client, second, plan, discount_rule_id=rule["id"], base_price="333.33")
    assert (m["discount_amount"], m["price"]) == ("33.33", "300.00")


# ---- money elsewhere ------------------------------------------------------------------------


def test_a_discount_sum_without_its_rule_is_refused(admin_client: TestClient) -> None:
    body = {"athlete_id": person(admin_client, "Одна"), "plan_id": plan_(admin_client)}
    r = admin_client.post(API, json={**body, "discount_amount": "120"})
    assert r.status_code == 422
    assert r.json()["errors"] == {"discount_rule_id": "membership.error.required"}


def test_debts_and_the_summary_go_by_the_total(admin_client: TestClient) -> None:
    first = person(admin_client, "Перша", None, MOTHER)
    second = person(admin_client, "Друга", None, MOTHER)
    plan = plan_(admin_client)
    rule = rule_(admin_client)
    issue(admin_client, first, plan)
    m = issue(admin_client, second, plan, discount_rule_id=rule["id"])
    assert admin_client.get(f"{API}/summary").json()["debt"] == "2280.00"
    r = admin_client.post(f"{API}/{m['id']}/payments", json={"amount": "1080"})
    assert r.status_code == 201
    assert admin_client.get(f"{API}/{m['id']}").json()["debt"] == "0.00"
    debtors = admin_client.get(API, params={"tab": "debtors"}).json()
    assert [x["athlete_id"] for x in debtors] == [first]


def test_a_membership_without_a_discount_is_as_before(admin_client: TestClient) -> None:
    a = person(admin_client, "Перша", None, MOTHER)
    person(admin_client, "Друга", None, MOTHER)
    plan = plan_(admin_client)
    rule_(admin_client)
    m = issue(admin_client, a, plan, price="800")  # an API client that asks for no discount
    assert (m["price"], m["base_price"], m["discount_amount"]) == ("800.00", "800.00", "0.00")


# ---- rights ---------------------------------------------------------------------------------


def test_only_an_administrator_sets_rules_and_joins_people(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    a, b = person(admin_client, "Аа", home), person(admin_client, "Бб", home)
    rule = rule_(admin_client)
    group = {"name": "Разом", "athlete_ids": [a, b]}
    made = admin_client.post(f"{API}/discounts/groups", json=group).json()["id"]
    for resource in ("membership", "membership.payment", "athlete.contacts"):
        set_level(admin_client, seed, resource, "write")
    body = {"name": "Моя", "value": "99"}
    base = f"{API}/discounts"
    answers = [
        coach_client.get(f"{base}/rules"),
        coach_client.post(f"{base}/rules", json=body),
        coach_client.put(f"{base}/rules/{rule['id']}", json=body),
        coach_client.delete(f"{base}/rules/{rule['id']}"),
        coach_client.get(f"{base}/groups"),
        coach_client.post(f"{base}/groups", json=group),
        coach_client.put(f"{base}/groups/{made}", json=group),
        coach_client.delete(f"{base}/groups/{made}"),
        coach_client.get(f"{base}/families"),
        coach_client.get("/admin/membership-discounts"),
        coach_client.get(f"/admin/membership-discounts/groups/{made}"),
    ]
    assert [r.status_code for r in answers] == [403] * len(answers)
    token = {"csrf_token": csrf(coach_client)}
    for path in ("rules", f"rules/{rule['id']}/delete", "groups", f"groups/{made}/delete"):
        r = coach_client.post(f"/admin/membership-discounts/{path}", data=token)
        assert r.status_code == 403, path


def test_a_coach_sees_no_names_he_may_not(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home, away = club(admin_client, "Дім", [seed.coach.id]), club(admin_client, "Чужий")
    a = person(admin_client, "Своя", home, MOTHER)
    b = person(admin_client, "Рідна", home, MOTHER)
    far = person(admin_client, "Далека", away, MOTHER)
    plan = plan_(admin_client)
    rule_(admin_client)
    query = {"athlete_id": a, "plan_id": plan}
    url = "/membership/discount-offer"
    assert coach_client.get(f"{API}/discounts/offer", params=query).status_code == 403
    assert coach_client.get(url, params=query).status_code == 403
    set_level(admin_client, seed, "membership", "read")
    assert coach_client.get(f"{API}/discounts/offer", params=query).status_code == 403
    set_level(admin_client, seed, "membership", "write")
    set_level(admin_client, seed, "athlete.contacts", "none")
    got = offer(coach_client, a, plan)
    assert got and (got["people"], got["others"]) == (3, [])
    set_level(admin_client, seed, "athlete.contacts", "read")
    got = offer(coach_client, a, plan)
    assert got and [o["athlete_id"] for o in got["others"]] == [b]
    html = coach_client.get(url, params=query).text
    assert "Рідна" in html and "Далека" not in html
    # Nothing at all about an athlete of another club.
    query["athlete_id"] = far
    assert coach_client.get(f"{API}/discounts/offer", params=query).status_code == 404
    assert "data-discount-offer" not in coach_client.get(url, params=query).text


def test_a_proposed_discount_is_approved_as_it_was_shown(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    a = person(admin_client, "Перша", home, MOTHER)
    person(admin_client, "Друга", home, MOTHER)
    plan = plan_(admin_client)
    rule = rule_(admin_client)
    set_level(admin_client, seed, "membership", "propose")
    r = coach_client.post(
        API, json={"athlete_id": a, "plan_id": plan, "discount_rule_id": rule["id"]}
    )
    assert r.status_code == 202, r.text
    change = r.json()["change_id"]
    assert "Друга дитина" in admin_client.get(f"/api/v1/changes/{change}").text
    admin_client.delete(f"{API}/discounts/rules/{rule['id']}")
    r = admin_client.post(f"/api/v1/changes/{change}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    m = admin_client.get(f"{API}/athletes/{a}").json()[0]
    assert (m["price"], m["base_price"], m["discount_name"]) == (
        "1080.00",
        "1200.00",
        "Друга дитина",
    )
    # A correction proposed on it: only what changes.
    r = coach_client.patch(f"{API}/{m['id']}", json={"base_price": "1000"})
    assert r.status_code == 202, r.text
    r = admin_client.post(f"/api/v1/changes/{r.json()['change_id']}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    m = admin_client.get(f"{API}/{m['id']}").json()
    assert (m["price"], m["discount_amount"]) == ("900.00", "100.00")
    # Without a discount a request names the price alone.
    again = {"athlete_id": a, "plan_id": plan, "price": "700", "confirm": True}
    r = coach_client.post(API, json=again)
    fields = admin_client.get(f"/api/v1/changes/{r.json()['change_id']}").text
    assert "discount" not in fields and "base_price" not in fields
    r = admin_client.post(f"/api/v1/changes/{r.json()['change_id']}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    assert "700.00" in {x["base_price"] for x in admin_client.get(f"{API}/athletes/{a}").json()}


@pytest.mark.parametrize(
    ("rule", "asked", "meanwhile", "shown"),
    [
        # The discount is removed by another request first; the base comes after it.
        ({}, {"base_price": "1000"}, {"discount_rule_id": None}, ("900.00", "1000.00", "100.00")),
        (
            {"kind": "amount", "value": "100"},
            {"base_price": "1000"},
            {"discount_rule_id": None},
            ("900.00", "1000.00", "100.00"),
        ),
        ({}, {"discount_rule_id": None}, {"base_price": "1500"}, ("1200.00", "1200.00", "0.00")),
        ({}, {"note": "Інше"}, {"base_price": "1500"}, ("1350.00", "1500.00", "150.00")),
    ],
    ids=["percent", "sum", "removal", "note"],
)
def test_the_sums_shown_are_the_sums_approved(
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
    rule: dict[str, Any],
    asked: dict[str, Any],
    meanwhile: dict[str, Any],
    shown: tuple[str, str, str],
) -> None:
    """The membership changed between the proposal and its approval."""
    home = club(admin_client, "Дім", [seed.coach.id])
    a = person(admin_client, "Перша", home, MOTHER)
    person(admin_client, "Друга", home, MOTHER)
    given = rule_(admin_client, **rule)
    m = issue(admin_client, a, plan_(admin_client), discount_rule_id=given["id"])
    set_level(admin_client, seed, "membership", "propose")
    r = coach_client.patch(f"{API}/{m['id']}", json=asked)
    assert r.status_code == 202, r.text
    assert admin_client.patch(f"{API}/{m['id']}", json=meanwhile).status_code == 200
    change = r.json()["change_id"]
    r = admin_client.post(f"/api/v1/changes/{change}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    got = admin_client.get(f"{API}/{m['id']}").json()
    assert (got["price"], got["base_price"], got["discount_amount"]) == shown
    assert got["discount_name"] == (None if shown[2] == "0.00" else "Друга дитина")
    assert "None" not in admin_client.get(f"/membership/{m['id']}").text


# ---- the settings page ----------------------------------------------------------------------


def test_the_settings_page(admin_client: TestClient, db: Session) -> None:
    page_url = "/admin/membership-discounts"
    a = person(admin_client, "Перша", None, MOTHER)
    b = person(admin_client, "Друга", None, MOTHER)
    c = person(admin_client, "Третя")
    plan = plan_(admin_client)
    page = admin_client.get(page_url)
    assert page.status_code == 200 and "data-families" in page.text
    token = {"csrf_token": csrf(admin_client, page_url)}
    form = {
        **token,
        "name": "Літо",
        "basis": "family",
        "min_people": "2",
        "kind": "percent",
        "value": "150",
        "plan_ids": [plan],
        "is_active": "true",
    }
    r = admin_client.post(f"{page_url}/rules", data=form)
    assert r.status_code == 422 and 'value="Літо"' in r.text and 'value="150"' in r.text
    r = admin_client.post(f"{page_url}/rules", data={**form, "value": "7,5"})
    assert r.status_code == 200 and "7,5\u00a0%" in r.text
    rule = admin_client.get(f"{API}/discounts/rules").json()[0]
    assert (rule["value"], rule["plan_ids"]) == ("7.50", [plan])
    # A sum in the currency of a plan; other plans do not fit it, and the page says so.
    euro = plan_(admin_client, name="Табір", currency="EUR")
    assert 'value="amount:EUR"' in admin_client.get(page_url).text
    in_euro = {**form, "name": "Євро", "kind": "amount:EUR", "value": "5"}
    r = admin_client.post(f"{page_url}/rules", data=in_euro)
    assert r.status_code == 422 and "в тій самій валюті" in r.text
    assert re.search(r'value="amount:EUR" selected', r.text)
    r = admin_client.post(
        f"{page_url}/rules", data={**in_euro, "plan_ids": [euro]}, follow_redirects=False
    )
    assert r.status_code == 303
    sums = {r["name"]: r for r in admin_client.get(f"{API}/discounts/rules").json()}
    assert (sums["Євро"]["kind"], sums["Євро"]["currency"]) == ("amount", "EUR")
    admin_client.delete(f"{API}/discounts/rules/{sums['Євро']['id']}")
    r = admin_client.post(f"{page_url}/rules", data={**form, "kind": "amount:ЖЖЖ"})
    assert r.status_code == 422 and "membership.discount.field" not in r.text
    # Without the switch the rule is off.
    form.pop("is_active")
    r = admin_client.post(f"{page_url}/rules/{rule['id']}", data={**form, "value": "8"})
    assert r.status_code == 200
    assert admin_client.get(f"{API}/discounts/rules").json()[0]["is_active"] is False
    r = admin_client.post(
        f"{page_url}/groups", data={**token, "name": "Разом", "athlete_ids": [a, c]}
    )
    assert r.status_code == 200 and "Третя" in r.text
    group = admin_client.get(f"{API}/discounts/groups").json()[0]["id"]
    url = f"{page_url}/groups/{group}"
    r = admin_client.post(url, data={**token, "name": "Разом", "athlete_ids": [a]})
    assert r.status_code == 422
    r = admin_client.post(url, data={**token, "name": "Разом", "athlete_ids": [a, b, c, ""]})
    assert r.status_code == 200
    assert len(admin_client.get(f"{API}/discounts/families").json()[0]) == 3
    for path in (f"rules/{rule['id']}", f"groups/{group}"):
        assert admin_client.post(f"{page_url}/{path}/delete", data=token).status_code == 200
    trash = admin_client.get("/admin/trash").text
    assert "Літо" in trash and "Разом" in trash
    log = admin_client.get("/admin/audit", params={"entity_type": "membership_discount_rule"}).text
    assert "Місячний" in log  # the plan by its name, not its id


def test_everything_is_off_with_the_module(admin_client: TestClient) -> None:
    disable_module(admin_client, "membership")
    for url in (
        "/admin/membership-discounts",
        "/membership/discount-offer",
        f"{API}/discounts/rules",
        f"{API}/discounts/families",
    ):
        assert admin_client.get(url).status_code == 404, url
