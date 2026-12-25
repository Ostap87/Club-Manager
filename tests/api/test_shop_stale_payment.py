"""Two people correct the payment of the same order from pages opened before either saved:
the first correction stands, the second page is told that the order has changed."""

from __future__ import annotations

import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import httpx
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.db import LOCK_WAIT
from app.modules.shop.payment import income
from tests.api.test_at_once import _headers, _together, live  # noqa: F401  (a fixture)
from tests.api.test_shop import _item, _order
from tests.api.test_shop_basket import _field, _line, _patch, _place, _step
from tests.conftest import Seed, club_day, page_csrf

ORDERS = "/api/v1/shop/orders"
CHANGED = "Замовлення щойно змінив хтось інший"


def _months() -> tuple[date, date, date]:
    """The first days of the month before last, of the last month and of this one."""
    this = club_day().replace(day=1)
    last = (this - timedelta(days=1)).replace(day=1)
    return (last - timedelta(days=1)).replace(day=1), last, this


def _rows(client: TestClient) -> dict[str, dict[str, Any]]:
    return {o["id"]: o for o in client.get(ORDERS).json()}


def _income(db: Session, seed: Seed) -> tuple[Decimal, Decimal]:
    """Of the month before last and of the last one."""
    db.expire_all()
    first, second, until = _months()
    return (
        income(db, seed.club.id, first, second, "UAH").value,
        income(db, seed.club.id, second, until, "UAH").value,
    )


def _group_was(html: str, order_id: str) -> str:
    """``was`` of the forms for the whole order, as the page sends it."""
    return _field(html.split(f'action="/shop/orders/{order_id}/together"', 1)[1], "was")


def _paid(client: TestClient, *prices: str, day: date) -> list[str]:
    items = [_item(client, f"Річ {n}", sizes=[], price=p) for n, p in enumerate(prices)]
    if len(items) == 1:
        ids = [_order(client, items[0]["id"], customer="Гість")["id"]]
    else:
        ids = [o["id"] for o in _place(client, *map(_line, items))]
    _step(client, ids[0], paid=True, paid_on=day.isoformat(), paid_method="cash")
    return ids


def test_the_second_old_page_does_not_move_a_payment(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _first, second, _this = _months()
    late, early = second, second - timedelta(days=1)  # the 1st, and the last day before it
    [one] = _paid(admin_client, "500", day=early)
    assert _income(db, seed) == (500, 0)
    html = admin_client.get("/shop/orders").text  # both tabs show this
    form = {
        "csrf_token": page_csrf(admin_client, "/shop/orders"),
        "was": _group_was(html, one),
        "paid": "1",
    }
    url = f"/shop/orders/{one}/together"
    admin_client.post(url, data={**form, "paid_on": late.isoformat(), "paid_method": "cash"})
    assert _income(db, seed) == (0, 500)
    r = admin_client.post(url, data={**form, "paid_on": early.isoformat(), "paid_method": "card"})
    assert r.status_code == 200 and CHANGED in r.text
    row = _rows(admin_client)[one]
    assert (row["paid_on"], row["paid_method"]) == (late.isoformat(), "cash")
    assert _income(db, seed) == (0, 500)
    # "Not paid" of the old page takes nothing away either.
    assert CHANGED in admin_client.post(url, data={**form, "paid": "0"}).text
    assert _rows(admin_client)[one]["paid"] is True
    # A page opened again corrects it.
    form["was"] = _group_was(admin_client.get("/shop/orders").text, one)
    admin_client.post(url, data={**form, "paid_on": early.isoformat(), "paid_method": "card"})
    assert _income(db, seed) == (500, 0)


def test_the_form_of_one_thing(admin_client: TestClient) -> None:
    _first, second, _this = _months()
    [one] = _paid(admin_client, "500", day=second)
    html = admin_client.get("/shop/orders").text
    url = f"/shop/orders/{one}"
    part = html.split(f'action="{url}"', 1)[1]
    names = ("was", "paid_was", "price", "price_was")
    form = {n: _field(part, n) for n in names}
    form |= {"csrf_token": page_csrf(admin_client, "/shop/orders"), "status": "new"}
    day = (second + timedelta(days=1)).isoformat()
    _patch(admin_client, one, paid=True, paid_on=day, paid_method="card", price="450")
    # The box unticked, or another price, over what somebody has corrected since.
    assert CHANGED in admin_client.post(url, data=form).text
    assert CHANGED in admin_client.post(url, data={**form, "paid": "1", "price": "400"}).text
    row = _rows(admin_client)[one]
    assert (row["paid"], row["paid_on"], row["price"]) == (True, day, "450.00")
    # The status alone does not touch the payment: it is saved, the payment stays.
    admin_client.post(url, data={**form, "paid": "1", "status": "ordered"})
    row = _rows(admin_client)[one]
    assert (row["status"], row["paid_on"], row["price"]) == ("ordered", day, "450.00")


def test_a_page_of_before_the_update(admin_client: TestClient) -> None:
    """Its mark says only the status: the payment is not changed by it, politely."""
    _first, second, _this = _months()
    a, b = _paid(admin_client, "500", "300", day=second)
    token = {"csrf_token": page_csrf(admin_client, "/shop/orders")}
    before = _rows(admin_client)
    pay = {**token, "paid": "1", "paid_on": club_day().isoformat(), "paid_method": "card"}
    for was in ("new+,new+", "new+", ",", "x" * 5000):
        r = admin_client.post(f"/shop/orders/{a}/together", data={**pay, "was": was})
        assert r.status_code == 200 and CHANGED in r.text, was[:20]
    off = {**token, "status": "new", "was": "new", "paid_was": "1"}
    assert CHANGED in admin_client.post(f"/shop/orders/{b}", data=off).text
    assert _rows(admin_client) == before


def test_a_basket_paid_in_part_and_a_cancelled_thing(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _first, second, _this = _months()
    early = second - timedelta(days=1)
    things = [_item(admin_client, f"Річ {n}", sizes=[], price="100") for n in range(3)]
    a, b, c = (o["id"] for o in _place(admin_client, *map(_line, things)))
    _patch(admin_client, a, paid=True, paid_on=early.isoformat(), paid_method="cash")
    _patch(admin_client, c, status="cancelled")
    was = _group_was(admin_client.get("/shop/orders").text, a)
    form = {"csrf_token": page_csrf(admin_client, "/shop/orders"), "was": was, "paid": "1"}
    form |= {"paid_method": "card", "paid_on": second.isoformat()}
    # The day of the paid one was corrected meanwhile: the rest is not paid by the old page.
    _patch(admin_client, a, paid=True, paid_on=second.isoformat())
    url = f"/shop/orders/{a}/together"
    assert CHANGED in admin_client.post(url, data=form).text
    assert _rows(admin_client)[b]["paid"] is False
    form["was"] = _group_was(admin_client.get("/shop/orders").text, a)
    admin_client.post(url, data=form)
    rows = _rows(admin_client)
    assert [rows[i]["paid_method"] for i in (a, b, c)] == ["cash", "card", None]
    assert rows[c]["paid"] is False and _income(db, seed) == (0, 200)


def test_the_api_offers_the_same_check(admin_client: TestClient) -> None:
    _first, second, _this = _months()
    a, b = _paid(admin_client, "500", "300", day=second)
    seen = {i: o["seen"] for i, o in _rows(admin_client).items()}
    both = ",".join(seen[i] for i in sorted((a, b)))
    day = (second + timedelta(days=2)).isoformat()
    changed = _step(admin_client, a, paid=True, paid_on=day, was=both)
    r = _step(admin_client, a, 422, paid=True, paid_method="card", was=both)
    assert r["errors"] == {"status": "shop.error.order_changed"}
    r = _patch(admin_client, a, 422, paid=False, was=seen[a])
    assert r["errors"] == {"status": "shop.error.order_changed"}
    fresh = {o["id"]: o["seen"] for o in changed}
    assert _patch(admin_client, a, paid_method="card", was=fresh[a])["paid_method"] == "card"
    # Without it everything is as it was.
    assert _patch(admin_client, a, paid=False)["paid"] is False
    assert _step(admin_client, a, paid=False)[1]["paid"] is False


def test_corrections_at_the_same_moment(
    admin_client: TestClient,
    live: str,  # noqa: F811
    db: Session,
    seed: Seed,
) -> None:
    """One of them is written, whole; the others are told."""
    _first, second, _this = _months()
    ids = _paid(admin_client, "500", "300", day=second)
    rows = _rows(admin_client)
    was = ",".join(rows[i]["seen"] for i in sorted(ids))
    days = [second - timedelta(days=1), second + timedelta(days=1)] * 3
    asks: list[tuple[str, str, Any]] = [
        (
            "PATCH",
            f"{ORDERS}/{ids[n % 2]}/together",
            {
                "paid": True,
                "paid_on": d.isoformat(),
                "paid_method": ("card", "transfer")[n % 2],
                "was": was,
            },
        )
        for n, d in enumerate(days)
    ]
    answers = _together(live, asks, _headers(admin_client))
    assert Counter(a.status_code for a in answers) == {200: 1, 422: 5}
    won = next(a.json() for a in answers if a.status_code == 200)
    rows = _rows(admin_client)
    assert {(o["paid_on"], o["paid_method"]) for o in won} == {
        (rows[i]["paid_on"], rows[i]["paid_method"]) for i in ids
    }
    assert sum(_income(db, seed)) == 800


def test_an_old_page_does_not_cancel_what_was_paid_meanwhile(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _first, second, _this = _months()
    item = _item(admin_client, "Річ", sizes=[], price="500")
    one = _order(admin_client, item["id"], customer="Гість")["id"]
    url = f"/shop/orders/{one}"
    part = admin_client.get("/shop/orders").text.split(f'action="{url}"', 1)[1]
    names = ("was", "paid_was", "price", "price_was")
    form = {n: _field(part, n) for n in names} | {"status": "cancelled"}
    form["csrf_token"] = page_csrf(admin_client, "/shop/orders")
    _patch(admin_client, one, paid=True, paid_on=second.isoformat(), paid_method="cash")
    # The page of today, and one of before 1.5.1, which says the status alone.
    for was in (form["was"], "new"):
        assert CHANGED in admin_client.post(url, data={**form, "was": was}).text
        assert _rows(admin_client)[one]["status"] == "new" and _income(db, seed) == (0, 500)
    # Another step does not touch the money and is saved.
    admin_client.post(url, data={**form, "status": "ordered"})
    assert _rows(admin_client)[one]["status"] == "ordered"
    # A page that shows the payment cancels it: somebody has seen what they do.
    part = admin_client.get("/shop/orders").text.split(f'action="{url}"', 1)[1]
    again = {**form, "was": _field(part, "was"), "paid": "1", "paid_was": "1"}
    admin_client.post(url, data=again)
    assert _rows(admin_client)[one]["status"] == "cancelled"
    # Of what nobody has paid, a page of before 1.5.1 still cancels.
    two = _order(admin_client, item["id"], customer="Гість")["id"]
    admin_client.post(f"/shop/orders/{two}", data={**form, "was": "new"})
    assert _rows(admin_client)[two]["status"] == "cancelled"


def test_a_refusal_lets_the_lock_go(admin_client: TestClient, live: str) -> None:  # noqa: F811
    """Refused API calls and forms for the same order at one moment: a refusal that keeps
    the write lock makes a form wait for it inside the event loop, and all stands still."""
    item = _item(admin_client, "Річ", sizes=[], price="500")
    one = _order(admin_client, item["id"], customer="Гість")["id"]
    headers = _headers(admin_client)
    gate = threading.Barrier(16)

    def ask(n: int) -> int:
        with httpx.Client(base_url=live, headers=headers, timeout=60) as http:
            gate.wait(60)
            if n % 2:
                form = {"status": "ordered", "was": "issued"}
                return http.post(f"/shop/orders/{one}/together", data=form).status_code
            body = {"status": "ordered", "was": "issued"}
            return http.patch(f"{ORDERS}/{one}", json=body).status_code

    began = time.monotonic()
    with ThreadPoolExecutor(16) as pool:
        answers = Counter(pool.map(ask, range(16)))
    assert answers == {422: 8, 303: 8}
    assert time.monotonic() - began < LOCK_WAIT / 1000
