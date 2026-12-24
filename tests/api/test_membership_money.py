"""Money of the memberships after the review of 1.4.0: a debt stays a debt when a newer
membership is issued or the athlete leaves, income of a month does not change after the
fact, dates lie in one range and no row can take a page down, the currency follows the
plan, and a payment or a second membership that looks like a slip is asked about."""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal
from html import unescape
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import Actor, ClubContext
from app.core.db import utcnow
from app.core.i18n import get_translator
from app.core.models import Role
from app.core.rbac.service import PermissionService
from app.modules.athletes.models import Athlete
from app.modules.membership import portal, widgets
from app.modules.membership.models import Membership, MembershipFreeze, Payment
from app.modules.membership.service import debt_flags
from app.modules.notifications import rules
from app.modules.notifications.models import ReminderRule
from tests.api.conftest_b import athlete, club, set_level
from tests.api.test_attention import _of
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed, club_day, page_csrf

TODAY = club_day()
API = "/api/v1/membership"
OLD = TODAY - timedelta(days=40)


def _plan(c: TestClient, name: str = "Місячний", price: str = "1200", **extra: Any) -> str:
    body = {"name": name, "price": price, "duration_months": 1, **extra}
    r = c.post(f"{API}/plans", json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _m(c: TestClient, a: str, plan: str, **extra: Any) -> dict[str, Any]:
    r = c.post(API, json={"athlete_id": a, "plan_id": plan, **extra})
    assert r.status_code == 201, r.text
    return dict(r.json())


def _pay(c: TestClient, m: str, amount: str, **extra: Any) -> Any:
    return c.post(f"{API}/{m}/payments", json={"amount": amount, **extra})


def _summary(c: TestClient) -> dict[str, Any]:
    r = c.get(f"{API}/summary")
    assert r.status_code == 200, r.text
    return dict(r.json())


def _text(html: str) -> str:
    return re.sub(r"\s+", " ", unescape(html)).replace("\xa0", " ")


def _admin_ctx(seed: Seed) -> ClubContext:
    return ClubContext(seed.club.id, Actor(seed.admin.id, "Admin", seed.club.id, Role.ADMIN))


def _coach_ctx(seed: Seed) -> ClubContext:
    return ClubContext(seed.club.id, Actor(seed.coach.id, "Coach", seed.club.id, Role.COACH))


@pytest.fixture
def renewed(admin_client: TestClient) -> dict[str, str]:
    """Somebody who did not pay for the membership of last month and has a new one, paid
    in full: the debt is for the earlier membership only."""
    a = athlete(admin_client, "Боржник", club(admin_client, "Дім"))
    plan = _plan(admin_client)
    old = _m(admin_client, a, plan, start_date=OLD.isoformat())
    new = _m(admin_client, a, plan, start_date=TODAY.isoformat())
    assert _pay(admin_client, new["id"], "1200").status_code == 201
    return {"a": a, "old": old["id"], "new": new["id"], "plan": plan}


# ---- 1. a debt stays a debt ---------------------------------------------------------------


def test_a_debt_stays_in_the_lists_after_the_next_membership(
    admin_client: TestClient, renewed: dict[str, str]
) -> None:
    [row] = admin_client.get(f"{API}?tab=debtors").json()
    assert row["id"] == renewed["new"] and row["debt"] == "0.00"
    [earlier] = row["debt_earlier"]
    assert earlier["membership_id"] == renewed["old"] and earlier["debt"] == "1200.00"

    s = _summary(admin_client)
    assert s["debt"] == "1200.00"
    [debtor] = s["debtors"]
    assert debtor["athlete_id"] == renewed["a"] and debtor["debt"] == "1200.00"
    assert debtor["membership_id"] == renewed["old"]
    assert debtor["memberships"] == [
        {"membership_id": renewed["old"], "debt": "1200.00", "earlier": True}
    ]

    page = admin_client.get("/membership?tab=debtors").text
    assert "Борг за попередні абонементи" in page
    assert f'href="/membership/{renewed["old"]}"' in page and "data-open-debt" in page
    summary_page = admin_client.get("/membership/summary").text
    assert "data-debt-earlier" in summary_page and "попередній абонемент" in summary_page
    # The page of the newer membership and the form of the next one both name it.
    assert "data-other-debts" in admin_client.get(f"/membership/{renewed['new']}").text
    form = admin_client.get(f"/membership/new?renew={renewed['new']}").text
    assert "data-old-debt" in form and "1 200" in _text(form)
    assert "data-debt-earlier" in admin_client.get(f"/athletes/{renewed['a']}").text


def test_a_debt_stays_on_the_other_screens(
    admin_client: TestClient, db: Session, seed: Seed, renewed: dict[str, str]
) -> None:
    ctx = _admin_ctx(seed)
    tile = widgets.overview(db, ctx)
    assert tile["debtors"] == 1 and tile["debt"].replace("\xa0", " ") == "1 200 ₴"

    [item] = _of(admin_client, "membership.debt")
    assert item["title"] == "Борг за попередній абонемент"
    assert item["href"] == f"/membership/{renewed['old']}"

    flags = debt_flags(db, ctx, [renewed["a"]], get_translator("uk"), TODAY)
    assert [f.label.replace("\xa0", " ") for f in flags[renewed["a"]]] == ["Борг 1 200 ₴"]

    body = {
        "dataset": "athletes",
        "filters": {"membership_state": "debtors"},
        "columns": ["last_name", "membership_debt"],
    }
    rows = admin_client.post("/api/v1/reports/run", json=body).json()["rows"]
    assert [r["cells"] for r in rows] == [["Боржник", "1200"]]

    card = portal.card(db, seed.club.id, db.get(Athlete, renewed["a"]), TODAY)
    assert card is not None and card["debt_plain"] == "1200.00"
    assert card["debt_earlier"].replace("\xa0", " ") == "1 200 ₴"
    assert portal.out(card)["to_pay"] == "1200.00"

    # Paid: gone from every screen.
    assert _pay(admin_client, renewed["old"], "1200").status_code == 201
    assert admin_client.get(f"{API}?tab=debtors").json() == []
    assert _summary(admin_client)["debt"] == "0.00"
    assert _of(admin_client, "membership.debt") == []
    db.expire_all()
    assert widgets.overview(db, ctx)["debtors"] == 0


def test_somebody_who_left_stays_among_the_debtors(admin_client: TestClient) -> None:
    a = athlete(admin_client, "Вибув", club(admin_client, "Дім"))
    m = _m(admin_client, a, _plan(admin_client))
    assert admin_client.patch(f"/api/v1/athletes/{a}", json={"status": "left"}).status_code == 200
    [row] = admin_client.get(f"{API}?tab=debtors").json()
    assert row["athlete_id"] == a and row["athlete_left"] is True
    # Only there: the other tabs are about those who train.
    assert admin_client.get(f"{API}?tab=all").json() == []
    assert admin_client.get(f"{API}?tab=active").json() == []
    s = _summary(admin_client)
    assert s["debt"] == "1200.00" and s["debtors"][0]["left"] is True
    assert "data-debtor-left" in admin_client.get("/membership?tab=debtors").text
    [item] = _of(admin_client, "membership.debt")
    assert item["subject"].endswith("(вибув)")
    assert _of(admin_client, "membership.term") == []
    assert _pay(admin_client, m["id"], "1200").status_code == 201
    assert admin_client.get(f"{API}?tab=debtors").json() == []


def test_the_debt_reminder_names_everything_and_is_not_missed(
    admin_client: TestClient, db: Session, seed: Seed, renewed: dict[str, str]
) -> None:
    late = athlete(admin_client, "Запізнілий", club(admin_client, "Другий"))
    # Entered today for a term that started ten days ago: the day of a rule "after 3
    # days" went by a week ago.
    m = _m(admin_client, late, renewed["plan"], start_date=(TODAY - timedelta(days=10)).isoformat())
    assert _pay(admin_client, m["id"], "200").status_code == 201
    rule = ReminderRule(
        club_id=seed.club.id,
        name="Борг",
        kind="membership_debt",
        days_before=3,
        send_time="09:00",
        enabled=True,
        destination_ids=[],
        user_ids=[],
        emails=[],
    )
    db.add(rule)
    db.commit()
    items = {i.athlete_id: i for i in rules.due_items(db, rule, TODAY)}
    assert set(items) == {late}  # the old debt of the other one is older than a month
    assert items[late].occasion == TODAY - timedelta(days=7)  # its day: told once
    assert items[late].context["debt"].replace("\xa0", " ") == "1 000 ₴"
    # On the day of the newer membership the sum is everything the person owes.
    rule.days_before = 0
    db.commit()
    assert _pay(admin_client, renewed["new"], "1", confirm=True).status_code == 201
    payments = admin_client.get(f"{API}/{renewed['new']}/payments").json()
    for p in payments:
        assert admin_client.delete(f"{API}/payments/{p['id']}").status_code == 204
    db.expire_all()
    found = {i.athlete_id: i for i in rules.due_items(db, rule, TODAY)}
    assert found[renewed["a"]].entity_id == renewed["new"]
    assert found[renewed["a"]].context["debt"].replace("\xa0", " ") == "2 400 ₴"


def test_a_second_membership_for_the_same_days_is_asked_about(admin_client: TestClient) -> None:
    a = athlete(admin_client, "Двічі", club(admin_client, "Дім"))
    plan = _plan(admin_client)
    first = _m(admin_client, a, plan)
    body = {"athlete_id": a, "plan_id": plan}
    r = admin_client.post(API, json=body)
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "membership_overlap"
    assert [x["id"] for x in r.json()["memberships"]] == [first["id"]]
    assert len(admin_client.get(f"{API}/athletes/{a}").json()) == 1
    # The form names the other one; saving again is the answer.
    csrf = page_csrf(admin_client, "/membership/new")
    form = {"csrf_token": csrf, "athlete_id": a, "plan_id": plan, "start_date": TODAY.isoformat()}
    page = admin_client.post("/membership/new", data=form)
    assert page.status_code == 422 and "data-overlap" in page.text
    assert f'href="/membership/{first["id"]}"' in page.text
    token = re.search(r'name="confirm" value="([^"]+)"', page.text)
    assert token is not None
    r = admin_client.post(
        "/membership/new", data={**form, "confirm": token.group(1)}, follow_redirects=False
    )
    assert r.status_code == 303
    assert admin_client.post(API, json={**body, "confirm": True}).status_code == 201
    assert len(admin_client.get(f"{API}/athletes/{a}").json()) == 3
    # The next one after the term asks nothing; neither does a correction that leaves
    # the term where it is.
    after = date.fromisoformat(first["end_date"]) + timedelta(days=1)
    assert admin_client.post(API, json={**body, "start_date": after.isoformat()}).status_code == 201
    assert admin_client.patch(f"{API}/{first['id']}", json={"note": "x"}).status_code == 200
    # Moved onto another one: asked.
    r = admin_client.patch(f"{API}/{first['id']}", json={"end_date": after.isoformat()})
    assert r.status_code == 409 and r.json()["detail"] == "membership_overlap"


# ---- 2. dates ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "dates",
    [
        {"start_date": "9999-12-15"},
        {"start_date": "0001-01-01"},
        {"start_date": "2206-01-01"},
        {"end_date": "9999-12-31"},
        {"start_date": "1999-12-31"},
    ],
)
def test_a_date_outside_the_range_is_refused(admin_client: TestClient, dates: dict) -> None:
    a = athlete(admin_client, "Далекий", club(admin_client, "Дім"))
    r = admin_client.post(API, json={"athlete_id": a, "plan_id": _plan(admin_client), **dates})
    assert r.status_code == 422, r.text
    assert set(r.json()["errors"].values()) == {"membership.error.date_range"}


def test_freeze_and_payment_dates_are_in_the_range(admin_client: TestClient) -> None:
    a = athlete(admin_client, "Далекий", club(admin_client, "Дім"))
    m = _m(admin_client, a, _plan(admin_client))["id"]
    start = TODAY.isoformat()
    for body in ({"start_date": start, "end_date": "9999-12-31"}, {"start_date": "0001-01-01"}):
        r = admin_client.post(f"{API}/{m}/freezes", json=body)
        assert r.status_code == 422, r.text
        assert "membership.error.date_range" in r.json()["errors"].values()
    r = _pay(admin_client, m, "100", paid_on="0001-01-01")
    assert r.status_code == 422 and r.json()["errors"] == {"paid_on": "membership.error.date_range"}
    # A date nobody can read is an error on the form, not today.
    csrf = page_csrf(admin_client, f"/membership/{m}")
    r = admin_client.post(
        f"/membership/{m}/payments",
        data={"csrf_token": csrf, "amount": "100", "paid_on": "2026-13-40"},
    )
    assert r.status_code == 200 and "data-pay-refused" in r.text
    assert "Вкажіть правильну дату." in r.text
    assert admin_client.get(f"{API}/{m}/payments").json() == []
    assert admin_client.get(f"{API}/{m}/freezes").json() == []


def test_a_membership_for_ever_from_before_takes_no_page_down(
    admin_client: TestClient, db: Session
) -> None:
    a = athlete(admin_client, "Вічний", club(admin_client, "Дім"))
    m = _m(admin_client, a, _plan(admin_client))["id"]
    row = db.get(Membership, m)
    assert row is not None
    row.end_date = date(9999, 12, 31)
    db.add(
        MembershipFreeze(club_id=row.club_id, membership_id=m, start_date=TODAY - timedelta(days=3))
    )
    far = _m(admin_client, athlete(admin_client, "Давній", None), _plan(admin_client, "Ще"))["id"]
    other = db.get(Membership, far)
    assert other is not None
    other.start_date, other.end_date = date(9999, 12, 1), date(9999, 12, 31)
    db.commit()
    urls = ("/?home=1", "/membership", "/membership?tab=all", f"/membership/{m}")
    for url in (*urls, f"/membership/{far}", f"/membership/new?renew={m}", f"/athletes/{a}"):
        assert admin_client.get(url).status_code == 200, url
    for url in (f"{API}?tab=all", f"{API}/{m}", f"{API}/{far}", f"{API}/summary"):
        assert admin_client.get(url).status_code == 200, url
    got = admin_client.get(f"{API}/{m}").json()
    assert got["effective_end_date"] == "9999-12-31" and got["frozen"] is True
    # It still opens for a correction that leaves its dates alone.
    r = admin_client.patch(f"{API}/{m}", json={"note": "назавжди", "end_date": "9999-12-31"})
    assert r.status_code == 200, r.text


def test_typed_dates_of_the_trials_take_no_page_down(admin_client: TestClient) -> None:
    for url in (
        "/trials?to=0001-01-01",
        "/trials?from=9999-12-31&to=9999-12-31",
        "/api/v1/trials?date_to=0001-01-01",
        "/api/v1/trials/stats?date_to=0001-01-01",
        "/api/v1/trials/stats?date_from=0001-01-01&date_to=0001-01-02",
    ):
        assert admin_client.get(url).status_code == 200, url


def test_a_trial_closed_by_a_person_is_not_turned_into_a_purchase(
    admin_client: TestClient,
) -> None:
    """ "Did not come" and "said no" are a person's words: a membership bought later
    does not rewrite them, and an open trial of the same kind still follows it."""
    day = (TODAY - timedelta(days=20)).isoformat()
    got: dict[str, str] = {}
    for last, status in (("Неприйшов", "no_show"), ("Відмовився", "declined"), ("Був", "")):
        body = {"first_name": "Тест", "last_name": last, "birth_date": "1995-05-05"}
        r = admin_client.post(
            "/api/v1/trials",
            json={"person": body, "first_contact_on": day, "trial_date": day},
        )
        assert r.status_code == 201, r.text
        trial = r.json()
        if status:
            r = admin_client.patch(f"/api/v1/trials/{trial['id']}", json={"status": status})
            assert r.status_code == 200, r.text
        _m(admin_client, trial["athlete_id"], _plan(admin_client, last))
        got[last] = trial["id"]
    admin_client.get("/api/v1/trials")  # the list brings the statuses up to date
    statuses = {k: admin_client.get(f"/api/v1/trials/{v}").json()["status"] for k, v in got.items()}
    assert statuses == {"Неприйшов": "no_show", "Відмовився": "declined", "Був": "converted"}


# ---- 3. income of a month does not change afterwards ------------------------------------------


def test_income_stays_when_the_card_goes_to_the_trash(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    a = athlete(admin_client, "Пішов", home)
    m = _m(admin_client, a, _plan(admin_client))
    assert _pay(admin_client, m["id"], "1200").status_code == 201
    for resource in ("membership", "membership.payment"):
        assert set_level(admin_client, seed, resource, "read") == 204
    assert admin_client.delete(f"/api/v1/athletes/{a}").status_code == 204
    s = _summary(admin_client)
    assert s["received"] == "1200.00" and s["payments"] == 1 and s["payers"] == 1
    page = admin_client.get("/membership/summary").text
    assert "data-payment-trash" in page and "Пішов" in page
    assert f'href="/membership/{m["id"]}"' not in page  # its page is in the trash too
    # The coach of that club still has the money in the sum, without the name.
    theirs = coach_client.get("/membership/summary").text
    assert "data-payment-trash" in theirs and "Пішов" not in theirs
    assert _summary(coach_client)["received"] == "1200.00"


def test_a_membership_with_payments_is_not_deleted(admin_client: TestClient, db: Session) -> None:
    a = athlete(admin_client, "Платник", club(admin_client, "Дім"))
    m = _m(admin_client, a, _plan(admin_client))["id"]
    assert _pay(admin_client, m, "500").status_code == 201
    r = admin_client.delete(f"{API}/{m}")
    assert r.status_code == 422 and r.json()["errors"] == {"_": "membership.error.has_payments"}
    csrf = page_csrf(admin_client, f"/membership/{m}")
    page = admin_client.post(f"/membership/{m}/delete", data={"csrf_token": csrf})
    assert page.status_code == 200 and "спершу видаліть кожну оплату" in page.text
    assert _summary(admin_client)["received"] == "500.00"
    # A membership deleted before this rule keeps its money in the month as well.
    row = db.get(Membership, m)
    assert row is not None
    row.deleted_at = utcnow()
    db.commit()
    s = _summary(admin_client)
    assert s["received"] == "500.00" and s["payments"] == 1
    assert "data-payment-deleted" in admin_client.get("/membership/summary").text
    row.deleted_at = None
    db.commit()
    # On purpose: the payment first, then the membership.
    [p] = admin_client.get(f"{API}/{m}/payments").json()
    assert admin_client.delete(f"{API}/payments/{p['id']}").status_code == 204
    assert admin_client.delete(f"{API}/{m}").status_code == 204
    assert _summary(admin_client)["received"] == "0.00"


# ---- 4. the currency ------------------------------------------------------------------------


def test_another_plan_brings_its_currency_with_the_price(admin_client: TestClient) -> None:
    a = athlete(admin_client, "Валюта", club(admin_client, "Дім"))
    uah = _plan(admin_client, "Гривня")
    eur = _plan(admin_client, "Євро", price="50", currency="EUR")
    m = _m(admin_client, a, uah)["id"]
    r = admin_client.patch(f"{API}/{m}", json={"plan_id": eur})
    assert r.status_code == 200, r.text
    assert (r.json()["price"], r.json()["currency"]) == ("50.00", "EUR")
    # The form sends the price it showed: the old number is not a price in euros.
    back = admin_client.patch(f"{API}/{m}", json={"plan_id": uah, "price": "50"})
    assert (back.json()["price"], back.json()["currency"]) == ("1200.00", "UAH")
    # A price given with the plan is taken as it is.
    r = admin_client.patch(f"{API}/{m}", json={"plan_id": eur, "price": "45"})
    assert (r.json()["price"], r.json()["currency"]) == ("45.00", "EUR")
    # Money paid in the old currency: the plan of another currency is refused.
    assert _pay(admin_client, m, "10").status_code == 201
    r = admin_client.patch(f"{API}/{m}", json={"plan_id": uah})
    assert r.status_code == 422
    assert r.json()["errors"] == {"plan_id": "membership.error.currency_paid"}
    assert admin_client.get(f"{API}/{m}").json()["currency"] == "EUR"


def test_a_plan_takes_the_currencies_of_the_shop(admin_client: TestClient) -> None:
    body = {"name": "Z", "price": "1", "duration_months": 1}
    r = admin_client.post(f"{API}/plans", json={**body, "currency": "zz"})
    assert r.status_code == 422 and r.json()["errors"] == {"currency": "membership.error.currency"}
    r = admin_client.post(f"{API}/plans", json={**body, "currency": "usd"})
    assert r.status_code == 201 and r.json()["currency"] == "USD"
    # A correction that does not name the currency keeps it.
    r = admin_client.patch(f"{API}/plans/{r.json()['id']}", json={**body, "price": "2"})
    assert r.status_code == 200 and r.json()["currency"] == "USD"
    page = admin_client.get("/admin/membership-plans").text
    assert '<option value="EUR"' in page


def test_debts_of_two_currencies_are_not_added_up(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім")
    a, b = athlete(admin_client, "Гривня", home), athlete(admin_client, "Євро", home)
    _m(admin_client, a, _plan(admin_client))
    _m(admin_client, b, _plan(admin_client, "EUR", price="50", currency="EUR"))
    tile = widgets.overview(db, _admin_ctx(seed))
    assert tile["debtors"] == 2 and tile["debt"].replace("\xa0", " ") == "1 200 ₴ + 50 €"
    s = _summary(admin_client)
    assert s["debt"] == "1200.00"
    assert sorted((d["debt"], d["currency"]) for d in s["debtors"]) == [
        ("1200.00", "UAH"),
        ("50.00", "EUR"),
    ]


def test_the_tile_does_not_tell_who_owes_to_one_the_debtors_are_hidden_from(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    _m(admin_client, athlete(admin_client, "Боржник", home), _plan(admin_client))
    for resource in ("membership", "membership.payment"):
        assert set_level(admin_client, seed, resource, "read") == 204
    assert widgets.overview(db, _coach_ctx(seed))["can_pay"] is True
    ui_set(admin_client, "ui:membership.tab.debtors", False)
    db.info.pop("scm.hidden_ui", None)  # what is hidden is remembered for one request
    assert widgets.overview(db, _coach_ctx(seed))["can_pay"] is False
    assert PermissionService(db, _coach_ctx(seed).actor).can_read("membership.payment")


# ---- 5. payments that look like a slip are asked about ----------------------------------------


def test_a_payment_above_the_debt_or_like_another_one_is_asked_about(
    admin_client: TestClient, db: Session
) -> None:
    a = athlete(admin_client, "Переплата", club(admin_client, "Дім"))
    m = _m(admin_client, a, _plan(admin_client))["id"]
    r = _pay(admin_client, m, "5000")
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "payment_over_debt" and r.json()["debt"] == "1200.00"
    assert _pay(admin_client, m, "400").status_code == 201
    r = _pay(admin_client, m, "400")
    assert r.status_code == 409 and r.json()["detail"] == "payment_duplicate"
    assert len(r.json()["ids"]) == 1
    # Another day is another payment.
    day = (TODAY - timedelta(days=1)).isoformat()
    assert _pay(admin_client, m, "400", paid_on=day).status_code == 201
    r = _pay(admin_client, m, "400")
    assert r.json()["reasons"] == ["payment_duplicate"]
    assert _pay(admin_client, m, "400", confirm=True).status_code == 201
    assert admin_client.get(f"{API}/{m}").json()["debt"] == "0.00"
    # Everything is paid: more is asked about, and taken when the person says so.
    r = _pay(admin_client, m, "400")
    assert r.json()["reasons"] == ["payment_over_debt", "payment_duplicate"]
    assert len(db.scalars(select(Payment).where(Payment.membership_id == m)).all()) == 3


def test_the_payment_dialog_asks_and_saving_again_answers(admin_client: TestClient) -> None:
    a = athlete(admin_client, "Діалог", club(admin_client, "Дім"))
    m = _m(admin_client, a, _plan(admin_client))["id"]
    csrf = page_csrf(admin_client, f"/membership/{m}")
    form = {"csrf_token": csrf, "amount": "5000", "paid_on": TODAY.isoformat()}
    page = admin_client.post(f"/membership/{m}/payments", data=form)
    assert page.status_code == 200 and "data-pay-refused" in page.text
    assert "Сума більша, ніж лишилося сплатити" in page.text and "Усе одно зберегти" in page.text
    assert admin_client.get(f"{API}/{m}/payments").json() == []
    token = re.search(r'name="confirm" value="([^"]+)" data-pay-confirm', page.text)
    assert token is not None
    answer = {**form, "confirm": token.group(1)}
    r = admin_client.post(f"/membership/{m}/payments", data=answer, follow_redirects=False)
    assert r.status_code == 303
    [p] = admin_client.get(f"{API}/{m}/payments").json()
    assert p["amount"] == "5000.00"
    # Another question (now there is such a payment already): that answer does not cover it.
    again = admin_client.post(f"/membership/{m}/payments", data=answer)
    assert "data-pay-refused" in again.text
    assert len(admin_client.get(f"{API}/{m}/payments").json()) == 1


# ---- 8. the API summary ---------------------------------------------------------------------


def test_the_summary_counts_as_the_letter_does(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    a, b = athlete(admin_client, "Гривня", home), athlete(admin_client, "Євро", home)
    m1 = _m(admin_client, a, _plan(admin_client))["id"]
    m2 = _m(admin_client, b, _plan(admin_client, "EUR", price="50", currency="EUR"))["id"]
    assert _summary(admin_client)["received"] == "0.00"
    assert _pay(admin_client, m1, "1200").status_code == 201
    assert _pay(admin_client, m2, "50").status_code == 201
    s = _summary(admin_client)
    # The payments the sum is made of, and beside them those in another currency.
    assert (s["received"], s["payments"], s["foreign"]) == ("1200.00", 1, 1)
    assert s["debt"] == "0.00" and Decimal(s["debt"]) == 0
