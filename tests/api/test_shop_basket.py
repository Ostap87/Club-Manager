"""Several things in one order, the payment of an order and the shop's income, more photos
of an item, and the notice that an order can be picked up."""

from __future__ import annotations

import re
import threading
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.context import Actor, ClubContext
from app.core.db import get_db
from app.core.errors import ValidationFailed
from app.core.models import Role
from app.modules.notifications import cabinet
from app.modules.notifications.models import Delivery
from app.modules.shop.basket import clean_quantity
from app.modules.shop.models import ShopBasketLine, ShopItem, ShopOrder, ShopPhoto
from app.modules.shop.service import shop_service
from tests.api.conftest_b import athlete, club
from tests.api.test_admin import set_level
from tests.api.test_cabinet_minor import Teen, _told, teen  # noqa: F401  (a fixture)
from tests.api.test_portal import _account
from tests.api.test_shop import _item, _order
from tests.api.test_shop_cabinet import _ask, _family
from tests.api.test_shop_import import _api, _csv, _png, _zip
from tests.api.test_shop_stock import _counted, _left
from tests.conftest import Seed, club_day, page_csrf

TOGETHER = "/api/v1/shop/orders/together"
MINE = "/api/v1/my/shop/orders"
READY = "my.change_decided"


def _line(item: dict, size: str | None = None, quantity: int = 1) -> dict:
    return {"item_id": item["id"], "size": size, "quantity": quantity}


def _place(c: TestClient, *lines: dict, expect: int = 201, url: str = TOGETHER, **raw: Any) -> Any:
    if url == TOGETHER and "athlete_id" not in raw:
        raw.setdefault("customer", "Гість")
    r = c.post(url, json={"lines": list(lines), **raw})
    assert r.status_code == expect, r.text
    return r.json()


def _step(c: TestClient, order_id: str, expect: int = 200, **raw: Any) -> Any:
    r = c.patch(f"/api/v1/shop/orders/{order_id}/together", json=raw)
    assert r.status_code == expect, r.text
    return r.json()


def _patch(c: TestClient, order_id: str, expect: int = 200, **raw: Any) -> Any:
    r = c.patch(f"/api/v1/shop/orders/{order_id}", json=raw)
    assert r.status_code == expect, r.text
    return r.json()


# ---- the basket of the staff ----------------------------------------------------------


def test_basket_of_the_staff(admin_client: TestClient, db: Session) -> None:
    tee = _item(admin_client, "Футболка", price="500")
    cap = _item(admin_client, "Капа", sizes=[], price=None)
    token = page_csrf(admin_client, "/shop")
    form = {"csrf_token": token}

    def post(url: str, **data: str) -> Any:
        return admin_client.post(url, data={**form, **data}, follow_redirects=False)

    assert "data-basket-tab" not in admin_client.get("/shop").text
    for size, quantity in (("S", "1"), ("S", "2")):
        r = post(f"/shop/items/{tee['id']}/order", size=size, quantity=quantity, to_basket="1")
        assert r.status_code == 303 and r.headers["location"] == "/shop/basket"
    post(f"/shop/items/{cap['id']}/order", quantity="1", to_basket="1")
    assert db.scalars(select(ShopOrder)).all() == []
    page = admin_client.get("/shop/basket").text
    assert page.count("data-basket-line=") == 2 and "data-basket-tab" in page
    assert "без товарів, ціну яких уточнюють" in page
    lines = {x.item_id: x for x in db.scalars(select(ShopBasketLine))}
    assert lines[tee["id"]].quantity == 3

    # Too many, a size that is not there: told on the page of the item, the basket stays.
    r = post(f"/shop/items/{tee['id']}/order", size="S", quantity="98", to_basket="1")
    assert r.status_code == 422
    r = post(f"/shop/items/{tee['id']}/order", size="XXL", quantity="1", to_basket="1")
    assert r.status_code == 422
    line = lines[tee["id"]].id
    r = post("/shop/basket/lines", customer="Мама", **{f"quantity.{line}": "0"})
    assert r.status_code == 422 and 'value="0"' in r.text and 'value="Мама"' in r.text
    r = post("/shop/basket/lines", customer="Мама", **{f"quantity.{line}": "2"})
    assert r.status_code == 200 and 'value="Мама"' in r.text
    db.expire_all()
    assert db.get(ShopBasketLine, line).quantity == 2  # type: ignore[union-attr]

    # Nobody named: nothing is written and nothing is lost.
    r = post("/shop/basket")
    assert r.status_code == 422 and "data-basket-line=" in r.text
    r = post("/shop/basket", customer="Мама Олега", issued="1", paid="1", paid_method="card")
    assert r.status_code == 303 and r.headers["location"] == "/shop/orders"
    db.expire_all()
    orders = db.scalars(select(ShopOrder)).all()
    assert len(orders) == 2 and len({o.basket_id for o in orders}) == 1 and orders[0].basket_id
    assert {(o.status, o.paid, o.paid_method) for o in orders} == {("issued", True, "card")}
    assert all(o.paid_on is not None for o in orders)
    assert db.scalars(select(ShopBasketLine)).all() == []
    page = admin_client.get("/shop/orders?status=issued").text
    assert page.count("data-shop-group=") == 1 and page.count("data-shop-order=") == 2
    assert post("/shop/basket", customer="Х").status_code == 422  # empty

    # Not paid: the day and the way that stand on the form say nothing.
    post(f"/shop/items/{cap['id']}/order", quantity="1", to_basket="1")
    today = club_day().isoformat()
    r = post("/shop/basket", customer="Гість", paid_on=today, paid_method="cash")
    assert r.status_code == 303
    last = admin_client.get("/api/v1/shop/orders").json()[0]
    assert (last["status"], last["paid"], last["paid_on"]) == ("new", False, None)


def test_a_basket_is_its_owners(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    for resource in ("shop.item", "shop.order"):
        assert set_level(admin_client, seed, resource, "write") == 204
    item = _item(admin_client, sizes=[])
    data = {"csrf_token": page_csrf(admin_client, "/shop"), "to_basket": "1"}
    admin_client.post(f"/shop/items/{item['id']}/order", data=data)
    line = db.scalar(select(ShopBasketLine.id))
    token = {"csrf_token": page_csrf(coach_client, "/shop")}
    assert "data-basket-line=" not in coach_client.get("/shop/basket").text
    r = coach_client.post(f"/shop/basket/lines/{line}/remove", data=token)
    assert r.status_code == 404
    coach_client.post("/shop/basket/lines", data={**token, f"quantity.{line}": "5"})
    db.expire_all()
    assert db.scalar(select(ShopBasketLine.quantity)) == 1
    # What was taken off sale since is named, and the order is not made.
    r = admin_client.patch(f"/api/v1/shop/items/{item['id']}", json={"is_active": False})
    assert r.status_code == 200
    assert "data-line-error" in admin_client.get("/shop/basket").text
    r = admin_client.post("/shop/basket", data={"csrf_token": data["csrf_token"], "customer": "Х"})
    assert r.status_code == 422 and db.scalars(select(ShopOrder)).all() == []


# ---- one order of several things ------------------------------------------------------


def test_all_or_nothing(admin_client: TestClient, db: Session) -> None:
    tee, cap = _item(admin_client, "Футболка"), _item(admin_client, "Капа", sizes=[])
    r = _place(admin_client, _line(tee, "S"), _line(cap, "XL"), expect=422)
    assert list(r["errors"]) == ["lines.1"]
    _place(admin_client, expect=422)
    _place(admin_client, *[_line(cap)] * 11, expect=422)
    _place(admin_client, _line({"id": "nope"}), expect=404)
    assert db.scalars(select(ShopOrder)).all() == []
    one = _place(admin_client, _line(cap))
    assert len(one) == 1 and one[0]["basket_id"] is None


def test_steps_of_a_whole_order(admin_client: TestClient) -> None:
    glv = _counted(admin_client, {"S": 2}, name="Рукавиці")
    tee = _item(admin_client, "Футболка", sizes=[])
    first, second = _place(admin_client, _line(glv, "S", 2), _line(tee))
    old = _order(admin_client, tee["id"], customer="Старий")
    assert first["basket_id"] == second["basket_id"] and old["basket_id"] is None
    page = admin_client.get("/shop/orders").text
    assert page.count("data-shop-group=") == 2 and page.count("data-shop-order=") == 3
    # One order, one in each count.
    assert "data-step=" in page

    _step(admin_client, first["id"], status="ordered")
    done = _step(admin_client, second["id"], status="ready")
    assert {o["status"] for o in done} == {"ready"} and _left(admin_client, glv["id"]) == {"S": 0}
    # One of the two goes back to work and is the only one put aside again.
    _patch(admin_client, first["id"], status="ordered")
    assert _left(admin_client, glv["id"]) == {"S": 2}
    _step(admin_client, first["id"], status="issued")  # hands over what is ready
    by = {o["id"]: o["status"] for o in admin_client.get("/api/v1/shop/orders").json()}
    assert by[first["id"]] == "ordered"
    _step(admin_client, first["id"], status="cancelled")  # what is issued stays issued
    rows = admin_client.get("/api/v1/shop/orders?status=issued").json()
    assert [o["id"] for o in rows] == [second["id"]]
    _step(admin_client, first["id"], 422, status="new")


def test_a_step_that_cannot_be_made_changes_nothing(admin_client: TestClient) -> None:
    glv = _counted(admin_client, {"S": 1}, name="Рукавиці")
    tee = _item(admin_client, "Футболка", sizes=[], availability="to_order")
    first, second = _place(admin_client, _line(tee), _line(glv, "S"))
    taken = _order(admin_client, glv["id"], customer="Гість", size="S")
    _patch(admin_client, taken["id"], status="ready")
    r = _step(admin_client, first["id"], 422, status="ready")
    assert r["errors"] == {"status": "shop.error.stock_short_one"}
    rows = {o["id"]: o["status"] for o in admin_client.get("/api/v1/shop/orders").json()}
    assert rows[first["id"]] == rows[second["id"]] == "new"


def test_an_old_page_moves_nothing(admin_client: TestClient) -> None:
    tee = _item(admin_client, "Футболка", sizes=[])
    first, second = _place(admin_client, _line(tee), _line(tee))
    form = {"csrf_token": page_csrf(admin_client, "/shop/orders"), "status": "ready"}
    url = f"/shop/orders/{first['id']}/together"
    html = admin_client.get("/shop/orders").text
    old = _field(html.split(f'action="{url}"', 1)[1], "was")
    _patch(admin_client, second["id"], status="cancelled")
    admin_client.post(url, data={**form, "was": old})
    rows = {o["id"]: o["status"] for o in admin_client.get("/api/v1/shop/orders").json()}
    assert rows.get(first["id"]) == "new"
    html = admin_client.get("/shop/orders").text
    now = _field(html.split(f'action="{url}"', 1)[1], "was")
    r = admin_client.post(url, data={**form, "was": now}, follow_redirects=False)
    assert r.headers["location"] == "/shop/orders?status=open"
    rows = {o["id"]: o["status"] for o in admin_client.get("/api/v1/shop/orders").json()}
    assert rows[first["id"]] == "ready"


def test_two_orders_of_the_same_things_at_once(admin_client: TestClient, seed: Seed) -> None:
    a = _counted(admin_client, {"S": 1}, name="Рукавиці")
    b = _counted(admin_client, {"S": 1}, name="Щитки")
    ids = [
        _place(admin_client, *lines)[0]["id"]
        for lines in ((_line(a, "S"), _line(b, "S")), (_line(b, "S"), _line(a, "S")))
    ]
    actor = Actor(seed.admin.id, None, seed.club.id, Role.ADMIN)
    start, results = threading.Barrier(2), []

    def ready(order_id: str) -> None:
        with get_db().session() as session:
            svc = shop_service(session, ClubContext(seed.club.id, actor))
            order = svc.order(order_id)
            session.rollback()
            start.wait(10)
            try:
                svc.update_together(svc.order(order_id), {"status": "ready"})
                session.commit()
                results.append("ok")
            except ValidationFailed:
                session.rollback()
                results.append("short")
            del order

    threads = [threading.Thread(target=ready, args=(i,)) for i in ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sorted(results) == ["ok", "short"]
    assert _left(admin_client, a["id"]) == {"S": 0} and _left(admin_client, b["id"]) == {"S": 0}


def test_what_the_coach_sees_of_a_shared_order(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    for resource in ("shop.item", "shop.order"):
        assert set_level(admin_client, seed, resource, "write") == 204
    item = _item(admin_client, sizes=[])
    mine = athlete(admin_client, "Свій", club(admin_client, "Клуб А", [seed.coach.id]))
    other = athlete(admin_client, "Чужий", club(admin_client, "Клуб Б"))
    ours = _place(admin_client, _line(item), _line(item), athlete_id=mine)
    theirs = _place(admin_client, _line(item), _line(item), athlete_id=other)
    _step(coach_client, ours[0]["id"], status="ordered")
    _step(coach_client, theirs[0]["id"], 404, status="ordered")
    page = coach_client.get("/shop/orders").text
    assert page.count("data-shop-group=") == 1 and "Чужий" not in page


# ---- the payment ----------------------------------------------------------------------


def test_payment_of_an_order(admin_client: TestClient, db: Session) -> None:
    today = club_day()
    item = _item(admin_client, sizes=[])
    order = _order(admin_client, item["id"], customer="Гість")
    paid = _patch(admin_client, order["id"], paid=True)
    assert paid["paid_on"] and paid["paid_method"] is None
    day = (today - timedelta(days=9)).isoformat()
    paid = _patch(admin_client, order["id"], paid=True, paid_on=day, paid_method="cash")
    assert (paid["paid_on"], paid["paid_method"]) == (day, "cash")
    # Saving something else leaves it.
    assert _patch(admin_client, order["id"], paid=True, status="ready")["paid_on"] == day
    for bad in (
        {"paid_on": (today + timedelta(days=2)).isoformat()},
        {"paid_on": "1999-12-31"},
        {"paid_method": "bitcoin"},
    ):
        _patch(admin_client, order["id"], 422, paid=True, **bad)
    off = _patch(admin_client, order["id"], paid=False)
    assert (off["paid"], off["paid_on"], off["paid_method"]) == (False, None, None)
    _patch(admin_client, order["id"], 422, paid_on=day)

    # Paid before the update: no day, and none is made up by saving the order.
    row = db.get(ShopOrder, order["id"])
    assert row is not None
    row.paid = True
    db.commit()
    assert _patch(admin_client, order["id"], paid=True, status="issued")["paid_on"] is None
    assert "дата невідома" in admin_client.get("/shop/orders?status=all").text
    assert _patch(admin_client, order["id"], paid=True, paid_on=day)["paid_on"] == day


def _field(html: str, name: str) -> str:
    found = re.search(rf'name="{re.escape(name)}"[^>]* value="([^"]*)"', html)
    assert found, name
    return found.group(1)


def test_an_old_page_does_not_undo_a_payment(admin_client: TestClient) -> None:
    item = _item(admin_client, sizes=[], price="100")
    order = _order(admin_client, item["id"], customer="Гість")
    html = admin_client.get("/shop/orders").text
    names = ("csrf_token", "was", "paid_was", "price", "price_was")
    form = {n: _field(html, n) for n in names} | {"status": "ordered"}
    _patch(admin_client, order["id"], paid=True, paid_method="card", price="80")
    url = f"/shop/orders/{order['id']}"
    admin_client.post(url, data=form)
    row = admin_client.get("/api/v1/shop/orders").json()[0]
    assert (row["status"], row["paid"], row["paid_method"]) == ("ordered", True, "card")
    assert row["price"] == "80.00"
    # What was changed on the form is written.
    was = _field(admin_client.get("/shop/orders").text.split(f'action="{url}"', 1)[1], "was")
    form |= {"was": was, "paid_was": "1", "price_was": "80,00", "price": "75,50"}
    admin_client.post(url, data=form)
    row = admin_client.get("/api/v1/shop/orders").json()[0]
    assert (row["paid"], row["price"]) == (False, "75.50")
    _patch(admin_client, order["id"], 422, price="дорого")


def test_an_order_paid_in_part_says_what_is_due(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    parent, first, _second = _family(app, admin_client, db)
    a = _item(admin_client, "Дорога", sizes=[], price="500")
    b = _item(admin_client, "Дешева", sizes=[], price="300")
    rows = _place(parent, _line(a), _line(b), url=f"{MINE}/together", athlete_id=first)
    early = (club_day() - timedelta(days=5)).isoformat()
    _patch(admin_client, rows[0]["id"], paid=True, paid_on=early, paid_method="cash")
    page = admin_client.get("/shop/orders").text
    assert page.count("data-line-paid") == 1 and "Залишилося сплатити" in page
    assert "data-due" in parent.get("/my/shop/orders").text
    # Paid on two days: the form of both shows neither, and an empty one changes nothing.
    _patch(admin_client, rows[1]["id"], paid=True, paid_method="card")
    page = admin_client.get("/shop/orders").text
    assert page.count("data-line-paid") == 2 and "оплатили по-різному" in page
    done = _step(admin_client, rows[0]["id"], paid=True)
    assert {o["paid_method"] for o in done} == {"cash", "card"}
    assert early in {o["paid_on"] for o in done}


def test_payment_of_several_things(admin_client: TestClient) -> None:
    item = _item(admin_client, sizes=[])
    first, second, third = _place(admin_client, *[_line(item)] * 3)
    early = (club_day() - timedelta(days=5)).isoformat()
    _patch(admin_client, first["id"], paid=True, paid_on=early, paid_method="cash")
    _patch(admin_client, third["id"], status="cancelled")
    rows = {o["id"]: o for o in _step(admin_client, second["id"], paid=True, paid_method="card")}
    assert (rows[first["id"]]["paid_on"], rows[first["id"]]["paid_method"]) == (early, "cash")
    assert rows[second["id"]]["paid"] and rows[second["id"]]["paid_method"] == "card"
    assert not rows[third["id"]]["paid"]
    rows = {o["id"]: o for o in _step(admin_client, first["id"], paid=False)}
    assert not any(o["paid"] or o["paid_on"] for o in rows.values())


def _card(client: TestClient, month: str) -> dict[str, Any] | None:
    r = client.get("/api/v1/summary", params={"month": month})
    assert r.status_code == 200, r.text
    found = [s["data"] for s in r.json()["sections"] if s["key"] == "expenses"]
    return found[0] if found else None


def test_income_of_the_shop(admin_client: TestClient, db: Session) -> None:
    today = club_day()
    month, before = today.strftime("%Y-%m"), today.replace(day=1) - timedelta(days=1)
    assert _card(admin_client, month) is None
    item = _item(admin_client, sizes=[], price="100")
    euro = _item(admin_client, "Пояс", sizes=[], price="7", currency="EUR")
    ask = _item(admin_client, "Капа", sizes=[], price=None)
    _place(admin_client, _line(item, quantity=3), _line(euro), _line(ask), paid=True)
    old = _place(admin_client, _line(item), paid=True, paid_on=before.isoformat())
    gone = _place(admin_client, _line(item, quantity=50), paid=True)
    _patch(admin_client, gone[0]["id"], status="cancelled")
    _order(admin_client, item["id"], customer="Не платив")
    card = _card(admin_client, month)
    assert card is not None and card["shop"]["value"] == "300.00"
    assert card["shop"]["previous"] == "100.00"
    assert card["shop_notes"] == {"undated": 0, "foreign": 1, "unpriced": 1}
    assert card["balance"]["value"] == "300.00"
    # An order of before the update is told about and counted nowhere.
    row = db.get(ShopOrder, old[0]["id"])
    assert row is not None
    row.paid_on = None
    db.commit()
    card = _card(admin_client, month)
    assert card is not None and card["shop"]["previous"] == "0.00"
    assert card["shop_notes"]["undated"] == 1
    page = admin_client.get(f"/summary?month={month}").text
    assert 'data-summary-figure="shop"' in page and 'data-shop-note="undated"' in page


def test_income_of_the_shop_is_not_the_coachs(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    for resource in ("shop.item", "shop.order", "expense"):
        assert set_level(admin_client, seed, resource, "write") == 204
    assert set_level(admin_client, seed, "summary", "read") == 204
    _place(admin_client, _line(_item(admin_client, sizes=[])), paid=True)
    month = club_day().strftime("%Y-%m")
    assert _card(admin_client, month) is not None
    card = _card(coach_client, month)
    assert card is None or card["shop"] is None


# ---- the cabinet ----------------------------------------------------------------------


def test_basket_of_a_cabinet(app: FastAPI, admin_client: TestClient, db: Session) -> None:
    parent, first, _second = _family(app, admin_client, db)
    tee, cap = _item(admin_client, "Футболка"), _item(admin_client, "Капа", sizes=[])
    token = {"csrf_token": page_csrf(parent, "/my/shop")}
    for item, size in ((tee, "S"), (cap, "")):
        r = parent.post(
            f"/my/shop/items/{item['id']}/order",
            data={**token, "size": size, "quantity": "2", "to_basket": "1"},
            follow_redirects=False,
        )
        assert r.status_code == 303 and r.headers["location"] == "/my/shop/basket"
    assert parent.get("/my/shop/basket").text.count("data-basket-line=") == 2
    assert "data-basket-line=" not in admin_client.get("/shop/basket").text
    r = parent.post("/my/shop/basket", data=token)
    assert r.status_code == 422  # two children: for whom?
    r = parent.post("/my/shop/basket", data={**token, "athlete_id": first, "note": "Синє"})
    assert r.status_code == 200 and "data-cancel-together" in r.text
    assert r.text.count("data-my-order-group=") == 1 and r.text.count("data-my-order=") == 2
    orders = db.scalars(select(ShopOrder)).all()
    assert {o.note for o in orders} == {"Синє"} and orders[0].basket_id
    one = orders[0].id
    r = parent.post(f"/my/shop/orders/{one}/cancel", data={**token, "together": "1"})
    db.expire_all()
    assert {o.status for o in db.scalars(select(ShopOrder))} == {"cancelled"}


def test_what_is_typed_and_seen_counts(app: FastAPI, admin_client: TestClient, db: Session) -> None:
    parent, first, _second = _family(app, admin_client, db)
    tee = _item(admin_client, "Футболка", sizes=[], price="100")
    token = {"csrf_token": page_csrf(parent, "/my/shop"), "athlete_id": first}
    url = "/my/shop/basket"
    parent.post(f"/my/shop/items/{tee['id']}/order", data={**token, "to_basket": "1"})
    line = db.scalar(select(ShopBasketLine.id))
    form = {**token, "seen": _field(parent.get(url).text, "seen"), f"quantity.{line}": "3"}
    # The price has changed since the page was opened: nothing is ordered, it is said.
    admin_client.patch(f"/api/v1/shop/items/{tee['id']}", json={"price": "150"})
    r = parent.post(url, data=form)
    assert r.status_code == 422 and "змінилися ціна" in r.text and 'value="3"' in r.text
    assert db.scalars(select(ShopOrder)).all() == []
    r = parent.post(url, data=form | {"seen": _field(r.text, "seen")}, follow_redirects=False)
    assert r.status_code == 303
    (order,) = db.scalars(select(ShopOrder))
    assert (order.quantity, order.price) == (3, 150)
    # The same page sent once more.
    r = parent.post(url, data=form)
    assert r.status_code == 422 and "data-basket-gone" in r.text
    r = _place(parent, _line(tee, None, 5), _line(tee, None, 5), url=f"{MINE}/together", expect=422)
    assert "lines.1" in r["errors"]


def test_a_basket_sent_twice_at_once(admin_client: TestClient, seed: Seed, db: Session) -> None:
    item = _counted(admin_client, {"S": 5})
    data = {"csrf_token": page_csrf(admin_client, "/shop"), "size": "S", "to_basket": "1"}
    admin_client.post(f"/shop/items/{item['id']}/order", data=data)
    actor = Actor(seed.admin.id, None, seed.club.id, Role.ADMIN)
    start, results = threading.Barrier(2), []

    def send() -> None:
        with get_db().session() as session:
            svc = shop_service(session, ClubContext(seed.club.id, actor))
            start.wait(10)
            try:
                svc.place(svc.basket().take({}), {"customer": "Гість", "issued": "1", "paid": "1"})
                session.commit()
                results.append("ok")
            except ValidationFailed as exc:
                session.rollback()
                results.append(exc.errors["basket"])

    threads = [threading.Thread(target=send) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sorted(results) == ["ok", "shop.error.basket_empty"]
    assert _left(admin_client, item["id"]) == {"S": 4}


def test_limits_count_a_basket_once(app: FastAPI, admin_client: TestClient, db: Session) -> None:
    parent, first, second = _family(app, admin_client, db)
    items = [_item(admin_client, f"Річ {n}", sizes=[]) for n in range(10)]
    whole = [_line(i) for i in items]
    assert len(_place(parent, *whole, url=f"{MINE}/together", athlete_id=first)) == 10
    _ask(parent, items[0]["id"], athlete_id=second)  # still under the limit of ten
    r = _place(parent, *whole, url=f"{MINE}/together", expect=422, athlete_id=first)
    assert r["errors"] == {"basket": "shop.cabinet.error.duplicate_one"}
    _place(parent, _line(items[1], None, 6), url=f"{MINE}/together", expect=422, athlete_id=second)
    _place(parent, _line(items[1]), url=f"{MINE}/together", expect=422, athlete_id="nope")


def test_what_a_family_reads(
    app: FastAPI,
    admin_client: TestClient,
    teen: Teen,  # noqa: F811
    db: Session,
) -> None:
    mum, dad = teen.parent(), teen.parent("dad")
    own, hers = teen.order(teen.me), teen.order(mum)
    item = _item(admin_client, "Сумка", sizes=[])
    staff = _order(admin_client, item["id"], athlete_id=teen.id, note="Борг")["id"]

    def seen(c: TestClient) -> dict[str, bool]:
        return {o["id"]: o["own"] for o in c.get(MINE).json()}

    assert seen(teen.me) == {own: True}
    assert seen(mum) == {own: False, hers: True, staff: False}
    assert seen(dad) == {own: False, staff: False}
    assert "Борг" not in mum.get("/my/shop/orders").text + mum.get(MINE).text
    assert "data-not-own" in dad.get("/my/shop/orders").text
    for order in (own, staff):  # read only
        assert mum.post(f"{MINE}/{order}/cancel").status_code == 404


# ---- "it can be picked up" ------------------------------------------------------------


def _texts(db: Session, username: str) -> list[str]:
    """What waits to be sent: a notice that a newer one replaces is cancelled."""
    told = [d for d in _told(db, username, READY) if d.status != "cancelled"]
    return [f"{d.title} {d.body}" for d in told if "#order-" in (d.link or "")]


def test_the_family_hears_that_it_is_ready(
    admin_client: TestClient,
    teen: Teen,  # noqa: F811
    db: Session,
) -> None:
    mum = teen.parent()
    teen.parent("dad")
    hers = teen.order(mum)
    _patch(admin_client, hers, status="ordered")
    assert _texts(db, "mum") == []
    _patch(admin_client, hers, status="ready")
    (text,) = _texts(db, "mum")
    assert "Замовлення готове: Рашгард (M)" in text and "забрати в клубі" in text
    assert _texts(db, "dad") == [] and _texts(db, "teen") == []  # the other parent's request
    # Put back by mistake and ready again: told again, once.
    _patch(admin_client, hers, status="ordered")
    _patch(admin_client, hers, status="ready")
    assert len(_texts(db, "mum")) == 1

    # The child asked: the child and both parents hear it.
    _patch(admin_client, teen.order(teen.me), status="ready")
    assert [len(_texts(db, u)) for u in ("teen", "mum", "dad")] == [1, 2, 1]

    # Recorded by the staff, two things at one go: one notice names both.
    bag, tee = _item(admin_client, "Сумка", sizes=[]), _item(admin_client, "Футболка")
    order = _place(admin_client, _line(bag), _line(tee, "S"), athlete_id=teen.id)
    _step(admin_client, order[0]["id"], status="ready")
    assert "Сумка, Футболка (S)" in _texts(db, "dad")[-1]
    assert len(_texts(db, "teen")) == 1

    # A notice that still waits when everything was handed over is not sent any more.
    d = _told(db, "dad", READY)[-1]
    assert isinstance(d, Delivery) and cabinet.still_allowed(db, d)
    _patch(admin_client, order[0]["id"], status="issued")
    db.expire_all()
    assert cabinet.still_allowed(db, d)
    _patch(admin_client, order[1]["id"], status="issued")
    db.expire_all()
    assert not cabinet.still_allowed(db, d)


def test_no_ready_thing_is_forgotten(
    admin_client: TestClient,
    teen: Teen,  # noqa: F811
    db: Session,
) -> None:
    teen.parent()
    things = [_item(admin_client, f"Річ {n}", sizes=[]) for n in range(5)]
    order = _place(admin_client, *[_line(t) for t in things], athlete_id=teen.id)
    first, second = order[0]["id"], order[1]["id"]
    _patch(admin_client, first, status="ready")
    told = _told(db, "mum", READY)
    for d in told:
        d.status = "sent"  # and it went back after that
    db.commit()
    _patch(admin_client, first, status="ordered")
    _step(admin_client, first, status="ready")
    text = _texts(db, "mum")[-1]
    assert "Річ 0, Річ 1, Річ 2 (+2)" in text
    # One of them moves back and forth before the notice is sent: the others stay in it.
    _patch(admin_client, second, status="ordered")
    _patch(admin_client, second, status="ready")
    assert len(_texts(db, "mum")) == 2 and "Річ 0, Річ 1, Річ 2 (+2)" in _texts(db, "mum")[-1]


def test_nobody_is_told_of_a_guests_order(admin_client: TestClient, db: Session) -> None:
    order = _order(admin_client, _item(admin_client, sizes=[])["id"], customer="Гість")
    _patch(admin_client, order["id"], status="ready")
    assert db.scalars(select(Delivery)).all() == []


# ---- photos ---------------------------------------------------------------------------


def _files(settings: Settings) -> set[Path]:
    return {p for p in settings.data_dir.rglob("*.jpg") if "shop" in p.parts}


def test_photos_of_an_item(admin_client: TestClient, db: Session, settings: Settings) -> None:
    item = _item(admin_client)
    page = f"/shop/items/{item['id']}/photos"
    token = {"csrf_token": page_csrf(admin_client, page)}
    colours = [(n * 30, 10, 10) for n in range(7)]
    pics = [("photos", (f"{n}.png", _png(c), "image/png")) for n, c in enumerate(colours)]
    assert admin_client.post(page, data=token).status_code == 422
    assert admin_client.post(page, data=token, files=pics).status_code == 422
    bad = [pics[0], ("photos", ("x.png", b"not a photo", "image/png"))]
    assert admin_client.post(page, data=token, files=bad).status_code == 422
    assert _files(settings) == set()  # all or none

    r = admin_client.post(page, data=token, files=pics[:3])
    assert r.status_code == 200 and r.text.count("data-photo=") == 2
    db.expire_all()
    row = db.get(ShopItem, item["id"])
    assert row is not None and row.photo_key and len(row.more_photos) == 2
    main, second = row.photo_sha256, row.more_photos[0]
    admin_client.post(page, data=token, files=pics[:3])  # the same again: nothing new
    assert len(db.scalars(select(ShopPhoto)).all()) == 2 and len(_files(settings)) == 6
    r = admin_client.post(f"{page}/{second.id}/main", data=token)
    db.expire_all()
    row = db.get(ShopItem, item["id"])
    assert row is not None and row.photo_sha256 != main
    assert main in {p.photo_sha256 for p in row.more_photos}
    photo = admin_client.get(f"/api/v1/shop/items/{item['id']}").json()["photos"][0]
    for url in (photo["url"], photo["url"] + "?size=thumb"):
        assert admin_client.get(url).headers["content-type"] == "image/jpeg"
    r = admin_client.post(f"{page}/{photo['id']}/remove", data=token)
    assert r.status_code == 200 and admin_client.get(photo["url"]).status_code == 404
    assert len(_files(settings)) == 4
    # Without the main one the next takes its place.
    r = admin_client.delete(f"/api/v1/shop/items/{item['id']}/photo")
    assert r.json()["photo_url"] and r.json()["photos"] == [] and len(_files(settings)) == 2
    assert "data-gallery" in admin_client.get(f"/shop/items/{item['id']}").text


def test_who_sees_the_photos(
    app: FastAPI,
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
    db: Session,
) -> None:
    parent, _first, _second = _family(app, admin_client, db)
    assert set_level(admin_client, seed, "shop.item", "read") == 204
    item, other = _item(admin_client), _item(admin_client, "Інше")
    api = f"/api/v1/shop/items/{item['id']}/photos"
    for n in range(2):
        r = admin_client.post(api, files={"file": ("a.png", _png((n * 90, 0, 0)), "image/png")})
        assert r.status_code == 200, r.text
    photo = r.json()["photos"][0]["id"]
    assert coach_client.get(f"/shop/items/{item['id']}/photos/{photo}").status_code == 200
    assert coach_client.get(f"/shop/items/{item['id']}/photos").status_code == 403
    r = coach_client.post(api, files={"file": ("a.png", _png(), "image/png")})
    assert r.status_code == 403 and coach_client.delete(f"{api}/{photo}").status_code == 403
    mine = f"/my/shop/items/{item['id']}/photos/{photo}"
    assert parent.get(mine).status_code == 200
    assert mine in parent.get(f"/my/shop/items/{item['id']}").text
    assert parent.get(f"/my/shop/items/{other['id']}/photos/{photo}").status_code == 404
    admin_client.patch(f"/api/v1/shop/items/{item['id']}", json={"is_active": False})
    assert parent.get(mine).status_code == 404
    assert admin_client.delete(f"{api}/{photo}").json()["photos"] == []


@pytest.mark.parametrize("raw", ["0", "6", "-1", "багато", "1.5", "9" * 40])
def test_odd_quantities(app: FastAPI, admin_client: TestClient, db: Session, raw: str) -> None:
    parent, _first, _second = _family(app, admin_client, db)
    item = _item(admin_client, sizes=[])
    data = {"csrf_token": page_csrf(parent, "/my/shop"), "quantity": raw, "to_basket": "1"}
    assert parent.post(f"/my/shop/items/{item['id']}/order", data=data).status_code == 422


# ---- what an independent check found -------------------------------------------------


def _close(client: TestClient, athlete_id: str, relation: str) -> None:
    links = [x for x in _account(client, athlete_id)["links"] if x["relation"] == relation]
    url = f"/api/v1/athletes/{athlete_id}/account/links/{links[0]['id']}"
    assert client.delete(url).status_code == 204


def test_ready_is_told_to_the_parents_when_the_child_has_no_account_now(
    admin_client: TestClient,
    teen: Teen,  # noqa: F811
    db: Session,
) -> None:
    teen.parent()
    order = teen.order(teen.me)
    _close(admin_client, teen.id, "self")
    _patch(admin_client, order, status="ready")
    assert len(_texts(db, "mum")) == 1


def test_a_notice_of_what_was_handed_over_is_not_sent(
    admin_client: TestClient,
    teen: Teen,  # noqa: F811
    db: Session,
) -> None:
    teen.parent()
    bag, cap = _item(admin_client, "Сумка", sizes=[]), _item(admin_client, "Капа", sizes=[])
    a, b = _place(admin_client, _line(bag), _line(cap), athlete_id=teen.id)
    _patch(admin_client, a["id"], status="ready")
    _patch(admin_client, a["id"], status="issued")
    _patch(admin_client, b["id"], status="ready")
    (text,) = _texts(db, "mum")
    assert "Капа" in text and "Сумка" not in text


def test_a_minor_is_not_shown_the_payments(
    admin_client: TestClient,
    teen: Teen,  # noqa: F811
    db: Session,
) -> None:
    mum = teen.parent()
    bag = _item(admin_client, "Сумка", sizes=[], price="500")
    cap = _item(admin_client, "Капа", sizes=[], price="300")
    rows = _place(teen.me, _line(bag), _line(cap), url=f"{MINE}/together", athlete_id=teen.id)
    _patch(admin_client, rows[0]["id"], paid=True)
    assert "data-due" in mum.get("/my/shop/orders").text
    html = teen.me.get("/my/shop/orders").text
    assert "Сумка" in html and "data-due" not in html and "плачено" not in html
    assert {o["paid"] for o in teen.me.get(MINE).json()} == {None}  # nor by the API
    assert {o["paid"] for o in mum.get(MINE).json()} == {True, False}


def test_a_basket_is_listed_whole_or_not_at_all(
    admin_client: TestClient,
    teen: Teen,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.modules.shop import cabinet as shop_cabinet

    things = [
        _item(admin_client, name, sizes=[], price="100")
        for name in ("Річ А", "Річ Б", "Річ В", "Річ Г")
    ]
    _place(teen.me, _line(things[0]), _line(things[1]), url=f"{MINE}/together", athlete_id=teen.id)
    _place(teen.me, _line(things[2]), _line(things[3]), url=f"{MINE}/together", athlete_id=teen.id)
    monkeypatch.setattr(shop_cabinet, "ORDERS_SHOWN", 3)  # the limit falls inside a basket
    html = teen.me.get("/my/shop/orders").text
    assert re.findall(r'font-semibold">(Річ .)</p>', html) == ["Річ В", "Річ Г"]


def test_an_import_keeps_the_photo_chosen_as_the_main(
    admin_client: TestClient, db: Session
) -> None:
    red, green = _png((200, 0, 0)), _png((0, 200, 0))
    row = _csv("BAG;Сумка;merch;100;UAH;;in_stock;;bag.png;yes")
    _api(admin_client, row, _zip({"bag.png": red}), dry_run=False)
    item = admin_client.get("/api/v1/shop/items").json()[0]
    api = f"/api/v1/shop/items/{item['id']}"
    r = admin_client.post(f"{api}/photos", files={"file": ("b.png", green, "image/png")})
    page = f"/shop/items/{item['id']}/photos"
    form = {"csrf_token": page_csrf(admin_client, page)}
    admin_client.post(f"{page}/{r.json()['photos'][0]['id']}/main", data=form)

    def marks() -> list[str | None]:
        db.expire_all()
        row = db.get(ShopItem, item["id"])
        assert row is not None
        return [row.photo_sha256, *(p.photo_sha256 for p in row.more_photos)]

    before = marks()
    report = _api(admin_client, row, _zip({"bag.png": red}), dry_run=False)
    assert report["rows"][0]["photo_state"] == "same" and marks() == before
    # Chosen by hand as the main one, a photo is not among the others as well.
    r = admin_client.put(f"{api}/photo", files={"file": ("a.png", red, "image/png")})
    assert r.status_code == 200 and marks() == [before[1]]


def test_the_price_the_day_and_the_sum_of_one_thing(admin_client: TestClient) -> None:
    bag = _item(admin_client, "Сумка", sizes=[], price="500")
    cap = _item(admin_client, "Капа", sizes=[], price=None)
    a, b = _place(admin_client, _line(bag), _line(cap))
    _patch(admin_client, a["id"], paid=True, paid_method="cash")
    page = admin_client.get("/shop/orders").text
    assert "data-unpriced" in page and "Ще не оплачено товар без ціни" in page
    # The day of the one that is paid, on its own form.
    early = (club_day() - timedelta(days=3)).isoformat()
    form = {
        "csrf_token": page_csrf(admin_client, "/shop/orders"),
        "status": "new",
        "was": _field(page.split(f'action="/shop/orders/{a["id"]}"', 1)[1], "was"),
        "paid": "1",
        "paid_was": "1",
        "paid_on": early,
        "paid_on_was": club_day().isoformat(),
        "paid_method": "card",
        "paid_method_was": "cash",
        "price": "",
        "price_was": "500,00",
    }
    assert 'name="paid_on_was"' in page and 'name="paid_method_was"' in page
    admin_client.post(f"/shop/orders/{a['id']}", data=form)
    rows = {o["id"]: o for o in admin_client.get("/api/v1/shop/orders").json()}
    assert (rows[a["id"]]["paid_on"], rows[a["id"]]["paid_method"]) == (early, "card")
    assert rows[a["id"]]["price"] is None and rows[b["id"]]["paid"] is False


def test_odd_numbers_and_the_address_of_a_counted_page(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    parent, _first, _second = _family(app, admin_client, db)
    for client, home in ((admin_client, "/shop/basket"), (parent, "/my/shop/basket")):
        r = client.get(f"{home}/lines", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == home
    assert {clean_quantity(x, 99) for x in ("1_0", "٣", "+2", "0", "100", "a")} == {None}
    assert [clean_quantity(x, 99) for x in (" 4 ", 7, "", None)] == [4, 7, 1, 1]
