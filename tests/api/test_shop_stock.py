"""The number left of each size: goods that arrive, corrections with a reason, what an
order takes and gives back (two at once too), what is awaited and from when, the table of
sizes, the numbers in the import, who may do it and what a family sees."""

from __future__ import annotations

import base64
import json
import re
import threading
from datetime import date, timedelta
from html import unescape
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateIndex

from app.core.context import Actor, ClubContext
from app.core.db import get_db
from app.core.errors import ValidationFailed
from app.core.models import AuditLog, Role
from app.modules.shop.importer import parse_stock
from app.modules.shop.models import ShopItem, ShopOrder, ShopSize
from app.modules.shop.service import order_lock, shop_service
from app.modules.shop.stock import item_lock
from tests.api.conftest_b import athlete, club
from tests.api.test_admin import set_level
from tests.api.test_shop import _item, _order
from tests.api.test_shop_cabinet import _ask, _family
from tests.api.test_shop_import import _api, _csv
from tests.conftest import Seed, page_csrf


def _counted(client: TestClient, numbers: dict[str, int] | None = None, **over: Any) -> dict:
    """An item that counts, with these numbers left."""
    numbers = {"S": 3, "M": 1, "L": 0} if numbers is None else numbers
    body = {"sizes": [n for n in numbers if n], "count_stock": True, "availability": "in_stock"}
    item = _item(client, **{**body, **over})
    _receive(client, item["id"], numbers)
    return dict(client.get(f"/api/v1/shop/items/{item['id']}").json())


def _ids(client: TestClient, item_id: str) -> dict[str, str]:
    rows = client.get(f"/api/v1/shop/items/{item_id}").json()["size_rows"]
    return {r["name"]: r["id"] for r in rows}


def _receive(client: TestClient, item_id: str, numbers: dict[str, int], expect: int = 200) -> Any:
    ids = _ids(client, item_id)
    body = {"numbers": {ids[n]: v for n, v in numbers.items()}}
    r = client.post(f"/api/v1/shop/items/{item_id}/stock/receive", json=body)
    assert r.status_code == expect, r.text
    return r.json()


def _left(client: TestClient, item_id: str) -> dict[str, int | None]:
    rows = client.get(f"/api/v1/shop/items/{item_id}").json()["size_rows"]
    return {r["name"]: r["stock"] for r in rows}


def _states(client: TestClient, item_id: str) -> dict[str, str]:
    rows = client.get(f"/api/v1/shop/items/{item_id}").json()["size_rows"]
    return {r["name"]: r["availability"] for r in rows}


def _move(client: TestClient, order_id: str, status: str, expect: int = 200) -> Any:
    r = client.patch(f"/api/v1/shop/orders/{order_id}", json={"status": status})
    assert r.status_code == expect, r.text
    return r.json()


def _kinds(client: TestClient, item_id: str) -> list[tuple[str, int, int]]:
    moves = client.get(f"/api/v1/shop/items/{item_id}/stock").json()["moves"]
    return [(m["kind"], m["delta"], m["after"]) for m in moves]


# ---- the number --------------------------------------------------------------------------


def test_an_item_nobody_counts_works_as_before(admin_client: TestClient) -> None:
    item = _item(admin_client, availability="in_stock")
    assert item["count_stock"] is False and item["stock"] is None
    assert set(_states(admin_client, item["id"]).values()) == {"in_stock"}
    order = _order(admin_client, item["id"], customer="Гість", size="S", quantity=50)
    _move(admin_client, order["id"], "issued")
    assert _kinds(admin_client, item["id"]) == []
    _receive(admin_client, item["id"], {"S": 1}, 422)
    page = admin_client.get(f"/shop/items/{item['id']}/stock").text
    assert "data-not-counted" in page and "data-receive-form" not in page


def test_receive_and_correct(admin_client: TestClient, db: Session) -> None:
    item = _counted(admin_client, {"S": 3, "M": 0})
    ids = _ids(admin_client, item["id"])
    assert (item["stock"], item["availability"]) == (3, "in_stock")
    assert _states(admin_client, item["id"]) == {"S": "in_stock", "M": "out"}
    url = f"/api/v1/shop/items/{item['id']}/sizes/{ids['S']}/stock"
    assert admin_client.put(url, json={"stock": 2, "reason": " "}).status_code == 422
    assert admin_client.put(url, json={"stock": -1, "reason": "x"}).status_code == 422
    assert admin_client.put(url, json={"stock": 10000, "reason": "x"}).status_code == 422
    # Somebody changed the number since the person looked: nothing is written over it.
    r = admin_client.put(url, json={"stock": 9, "reason": "Перерахували", "was": 7})
    assert r.json()["errors"] == {"number": "shop.error.stock_changed"}
    r = admin_client.put(url, json={"stock": 2, "reason": "Пошкоджено", "was": 3})
    assert r.status_code == 200 and r.json()["stock"] == 2
    moves = r.json()["moves"]
    assert [(m["kind"], m["delta"], m["after"], m["note"]) for m in moves] == [
        ("corrected", -1, 2, "Пошкоджено"),
        ("received", 3, 3, None),
    ]
    # The change log has the number before and after.
    log = db.scalars(select(AuditLog).where(AuditLog.entity_type == "shop_size")).all()
    assert any((a.changes or {}).get("stock") == [3, 2] for a in log)
    for bad in ({"S": -1}, {"S": 0}, {"S": 9999}):
        _receive(admin_client, item["id"], bad, 422)
    assert _left(admin_client, item["id"]) == {"S": 2, "M": 0}
    other = _counted(admin_client, {"S": 1}, name="Інше")
    r = admin_client.post(
        f"/api/v1/shop/items/{item['id']}/stock/receive",
        json={"numbers": {_ids(admin_client, other["id"])["S"]: 1}},
    )
    assert r.status_code == 404  # a size of another item


def test_an_order_takes_when_put_aside_and_gives_back(admin_client: TestClient) -> None:
    item = _counted(admin_client, {"S": 3})
    order = _order(admin_client, item["id"], customer="Гість", size="S", quantity=2)
    assert _left(admin_client, item["id"]) == {"S": 3}  # a request reserves nothing
    _move(admin_client, order["id"], "ordered")
    assert _left(admin_client, item["id"]) == {"S": 3}
    _move(admin_client, order["id"], "ready")
    assert _left(admin_client, item["id"]) == {"S": 1}
    _move(admin_client, order["id"], "issued")
    _move(admin_client, order["id"], "issued")
    assert _left(admin_client, item["id"]) == {"S": 1}  # once
    _move(admin_client, order["id"], "cancelled")
    _move(admin_client, order["id"], "cancelled")
    assert _left(admin_client, item["id"]) == {"S": 3}
    _move(admin_client, order["id"], "issued")  # given out at once
    assert _left(admin_client, item["id"]) == {"S": 1}
    assert _kinds(admin_client, item["id"])[:3] == [
        ("taken", -2, 1),
        ("returned", 2, 3),
        ("taken", -2, 1),
    ]


def test_never_below_zero(admin_client: TestClient) -> None:
    item = _counted(admin_client, {"S": 1})
    first = _order(admin_client, item["id"], customer="Перший", size="S")
    second = _order(admin_client, item["id"], customer="Другий", size="S")
    _move(admin_client, first["id"], "ready")
    r = _move(admin_client, second["id"], "ready", 422)
    assert r["errors"] == {"status": "shop.error.stock_short"}
    assert _left(admin_client, item["id"]) == {"S": 0}
    page = admin_client.get("/shop/orders").text
    assert 'data-order-left="0"' in page
    # It is gone: no new request, neither by the page's choice nor past it.
    html = admin_client.get(f"/shop/items/{item['id']}").text
    assert "data-order-form" not in html
    assert _order(admin_client, item["id"], 422, customer="Третій", size="S")
    _move(admin_client, first["id"], "cancelled")
    _move(admin_client, second["id"], "ready")
    assert _left(admin_client, item["id"]) == {"S": 0}


def test_two_orders_at_once_take_one_thing_once(admin_client: TestClient, seed: Seed) -> None:
    item = _counted(admin_client, {"S": 1})
    orders = [_order(admin_client, item["id"], customer=f"К{n}", size="S")["id"] for n in range(6)]
    gate = threading.Barrier(len(orders))
    done: list[str] = []

    def put_aside(order_id: str) -> None:
        session = get_db().session()
        try:
            ctx = ClubContext(seed.club.id, Actor(seed.admin.id, "a", seed.club.id, Role.ADMIN))
            svc = shop_service(session, ctx)
            order = svc.order(order_id)
            gate.wait(10)
            svc.update_order(order, {"status": "ready"})
            session.commit()
            done.append("took")
        except ValidationFailed as exc:
            session.rollback()
            done.append(exc.errors["status"])
        finally:
            session.close()

    threads = [threading.Thread(target=put_aside, args=(o,)) for o in orders]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sorted(done) == ["shop.error.stock_short"] * 5 + ["took"]
    assert _left(admin_client, item["id"]) == {"S": 0}


def test_one_order_changed_twice_at_once_takes_once(admin_client: TestClient, seed: Seed) -> None:
    item = _counted(admin_client, {"S": 5})
    order_id = _order(admin_client, item["id"], customer="К", size="S")["id"]
    gate = threading.Barrier(4)

    def put_aside() -> None:
        session = get_db().session()
        try:
            ctx = ClubContext(seed.club.id, Actor(seed.admin.id, "a", seed.club.id, Role.ADMIN))
            svc = shop_service(session, ctx)
            order = svc.order(order_id)
            gate.wait(10)
            svc.update_order(order, {"status": "ready"})
            session.commit()
        finally:
            session.close()

    threads = [threading.Thread(target=put_aside) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert _left(admin_client, item["id"]) == {"S": 4}


def test_a_page_that_is_old_changes_nothing(admin_client: TestClient) -> None:
    item = _counted(admin_client, {"S": 2})
    order = _order(admin_client, item["id"], customer="Гість", size="S")
    token = page_csrf(admin_client, "/shop/orders")
    _move(admin_client, order["id"], "cancelled")
    r = admin_client.post(
        f"/shop/orders/{order['id']}",
        data={"csrf_token": token, "status": "ready", "was": "new"},
    )
    assert "щойно змінив хтось інший" in r.text
    assert _left(admin_client, item["id"]) == {"S": 2}


def test_saving_an_item_keeps_what_somebody_else_changed(
    admin_client: TestClient, seed: Seed
) -> None:
    """The item is read, a colleague saves a price, a new name of a size and an arrival,
    and only then the first person's change of the name is written."""
    soon = (date.today() + timedelta(days=30)).isoformat()
    item = _counted(admin_client, {"S": 1, "M": 0}, expected_on=soon)
    url = f"/api/v1/shop/items/{item['id']}"
    ids = _ids(admin_client, item["id"])
    with get_db().session() as session:
        ctx = ClubContext(seed.club.id, Actor(seed.admin.id, "a", seed.club.id, Role.ADMIN))
        svc = shop_service(session, ctx)
        old = svc.item(item["id"])
        assert admin_client.patch(url, json={"price": "777"}).status_code == 200
        r = admin_client.patch(f"{url}/sizes/{ids['M']}", json={"name": "Medium"})
        assert r.status_code == 200, r.text
        _receive(admin_client, item["id"], {"S": 1, "Medium": 1})
        svc.save_item({"name": "Нова назва"}, old)
        session.commit()
    now = admin_client.get(url).json()
    assert (now["name"], now["price"], now["expected_on"]) == ("Нова назва", "777.00", None)
    assert _left(admin_client, item["id"]) == {"S": 2, "Medium": 1}
    assert _ids(admin_client, item["id"])["Medium"] == ids["M"]


def test_goods_return_to_a_size_added_again(admin_client: TestClient) -> None:
    item = _counted(admin_client, {"S": 1, "M": 0})
    url = f"/api/v1/shop/items/{item['id']}"
    order = _order(admin_client, item["id"], customer="Гість", size="S")
    _move(admin_client, order["id"], "ready")
    sid = _ids(admin_client, item["id"])["S"]
    assert admin_client.patch(f"{url}/sizes/{sid}", json={"name": "Small"}).status_code == 200
    for sizes in (["M"], ["small", "M"]):
        assert admin_client.patch(url, json={"sizes": sizes}).status_code == 200
    _move(admin_client, order["id"], "cancelled")
    assert _left(admin_client, item["id"]) == {"small": 1, "M": 0}


def test_an_order_for_a_size_that_is_gone_is_not_given_out_in_silence(
    admin_client: TestClient,
) -> None:
    item = _counted(admin_client, {"": 2})
    order = _order(admin_client, item["id"], customer="Гість")
    url = f"/api/v1/shop/items/{item['id']}"
    sid = _ids(admin_client, item["id"])[""]
    r = admin_client.put(f"{url}/sizes/{sid}/stock", json={"stock": 0, "reason": "Перерахували"})
    assert r.status_code == 200
    assert admin_client.patch(url, json={"sizes": ["S", "M"]}).status_code == 200
    _move(admin_client, order["id"], "issued", 422)
    _move(admin_client, order["id"], "cancelled")


def test_in_stock_said_of_a_size_means_nothing_once_counted(admin_client: TestClient) -> None:
    item = _item(admin_client, availability="to_order", sizes=["S", "M"])
    url = f"/api/v1/shop/items/{item['id']}"
    sid = _ids(admin_client, item["id"])["S"]
    r = admin_client.patch(f"{url}/sizes/{sid}", json={"availability": "in_stock"})
    assert r.status_code == 200 and _states(admin_client, item["id"])["S"] == "in_stock"
    assert admin_client.patch(url, json={"count_stock": True}).status_code == 200
    assert _states(admin_client, item["id"]) == {"S": "to_order", "M": "to_order"}
    _order(admin_client, item["id"], customer="Гість", size="S", quantity=2)


def test_names_that_differ_in_capitals_only(admin_client: TestClient, db: Session) -> None:
    item = _counted(admin_client, {"S": 1, "M": 0})
    url = f"/api/v1/shop/items/{item['id']}"
    assert admin_client.patch(url, json={"sizes": ["S", "s"]}).status_code == 422
    # Such a pair from before stays while nobody touches the sizes.
    db.add(ShopSize(club_id=db.get(ShopItem, item["id"]).club_id, item_id=item["id"], name="s"))
    db.commit()
    assert admin_client.patch(url, json={"price": "5"}).status_code == 200
    assert set(_left(admin_client, item["id"])) == {"S", "M", "s"}


def test_names_never_grow_past_one_line(admin_client: TestClient) -> None:
    names = ["A", *(f"розмір-{n:02}-довга" for n in range(11))]
    item = _item(admin_client, sizes=names)
    sid = _ids(admin_client, item["id"])[names[0]]
    url = f"/api/v1/shop/items/{item['id']}/sizes/{sid}"
    long = admin_client.patch(url, json={"name": "я" * 20})
    assert len(", ".join(names)) <= 200 < len(", ".join(["я" * 20, *names[1:]]))
    assert long.status_code == 422, long.text


def test_the_cell_of_numbers() -> None:
    assert parse_stock("S=3, M: 0") == {"S": 3, "M": 0} and parse_stock("7") == {"": 7}
    for bad in ("S=3, s=5", "S=3, S=3", "S", "S=-1", "S=1.5", "=3"):
        assert parse_stock(bad) is None, bad


def test_the_locks_as_postgresql_gets_them() -> None:
    """A new request refers to the item and must not wait for it; two changes of the same
    numbers, or of the same order, must."""
    item = str(item_lock("I", "C").compile(dialect=postgresql.dialect()))
    assert item.rstrip().endswith("FOR NO KEY UPDATE OF shop_item")
    order = str(order_lock("O").compile(dialect=postgresql.dialect()))
    assert order.rstrip().endswith("FOR UPDATE")
    only = next(i for i in ShopSize.__table__.indexes if i.name == "uq_shop_size_item_name")
    sql = str(CreateIndex(only).compile(dialect=postgresql.dialect()))
    assert "UNIQUE" in sql and "WHERE deleted_at IS NULL" in sql


# ---- sizes -------------------------------------------------------------------------------


def test_names_keep_their_numbers(admin_client: TestClient, db: Session) -> None:
    item = _counted(admin_client, {"S": 3, "M": 0})
    url = f"/api/v1/shop/items/{item['id']}"
    before = _ids(admin_client, item["id"])
    r = admin_client.patch(url, json={"sizes": ["XS", "s", "M"]})
    assert r.json()["sizes"] == ["XS", "s", "M"]
    after = _ids(admin_client, item["id"])
    assert (after["s"], after["M"]) == (before["S"], before["M"])
    assert _left(admin_client, item["id"]) == {"XS": 0, "s": 3, "M": 0}
    # A size with goods on the shelf is not taken off in silence; an empty one is.
    r = admin_client.patch(url, json={"sizes": ["M"]})
    assert r.status_code == 422 and r.json()["errors"] == {"sizes": "shop.error.size_has_stock"}
    assert admin_client.patch(url, json={"sizes": ["s"]}).json()["sizes"] == ["s"]
    assert admin_client.patch(url, json={"sizes": []}).status_code == 422
    # Renamed on the page of the stock: the number and the orders stay with it.
    order = _order(admin_client, item["id"], customer="Гість", size="s")
    r = admin_client.patch(f"{url}/sizes/{after['s']}", json={"name": "Small"})
    assert r.status_code == 200 and r.json()["sizes"][0]["name"] == "Small"
    _move(admin_client, order["id"], "ready")
    assert _left(admin_client, item["id"]) == {"Small": 2}
    assert admin_client.patch(f"{url}/sizes/{after['s']}", json={"name": "a,b"}).status_code == 422
    # The size goes, the order is cancelled: the goods bring it back.
    fix = {"stock": 0, "reason": "Перерахували"}
    assert admin_client.put(f"{url}/sizes/{after['s']}/stock", json=fix).status_code == 200
    assert admin_client.patch(url, json={"sizes": ["L"]}).status_code == 200
    _move(admin_client, order["id"], "cancelled")
    assert _left(admin_client, item["id"]) == {"L": 0, "Small": 1}


def test_one_size_counts_too(admin_client: TestClient) -> None:
    item = _counted(admin_client, {"": 2}, name="Капа", sizes=[])
    assert item["sizes"] == [] and item["stock"] == 2
    order = _order(admin_client, item["id"], customer="Гість", quantity=2)
    _move(admin_client, order["id"], "issued")
    got = admin_client.get(f"/api/v1/shop/items/{item['id']}").json()
    assert (got["stock"], got["availability"]) == (0, "out")
    assert _order(admin_client, item["id"], 422, customer="Гість")["errors"] == {
        "item_id": "shop.error.unavailable"
    }


def test_table_of_sizes(admin_client: TestClient) -> None:
    item = _item(admin_client, "Рукавиці", category="gloves", sizes=["S", "M"])
    ids = _ids(admin_client, item["id"])
    page = f"/shop/items/{item['id']}/stock"
    token = page_csrf(admin_client, page)
    form = {"csrf_token": token, f"ounces_{ids['S']}": "10", f"weight_{ids['M']}": "65–80"}
    r = admin_client.post(f"{page}/chart", data=form, follow_redirects=False)
    assert r.status_code == 303
    html = admin_client.get(f"/shop/items/{item['id']}").text
    table = html[html.index("data-size-table") :]
    assert "Унції" in table and "Вага, кг" in table and "Зріст, см" not in table
    assert '<th scope="row"' not in table  # it would show "Small" in capitals
    assert "65–80" in table
    long = admin_client.post(f"{page}/chart", data={**form, f"ounces_{ids['S']}": "x" * 41})
    assert long.status_code == 422 and "до 40 символів" in long.text


# ---- what is awaited ---------------------------------------------------------------------


def test_expected_day(app: FastAPI, admin_client: TestClient, db: Session) -> None:
    parent, first, _second = _family(app, admin_client, db)
    today = date.today()
    soon, over = today + timedelta(days=20), today - timedelta(days=2)
    item = _counted(admin_client, {"S": 1, "M": 0}, availability="to_order")
    url = f"/api/v1/shop/items/{item['id']}"
    assert _states(admin_client, item["id"]) == {"S": "in_stock", "M": "to_order"}
    assert admin_client.patch(url, json={"expected_on": over.isoformat()}).status_code == 422
    assert admin_client.patch(url, json={"expected_on": "2999-01-01"}).status_code == 422
    assert admin_client.patch(url, json={"expected_on": "колись"}).status_code == 422
    r = admin_client.patch(url, json={"expected_on": soon.strftime("%d.%m.%Y")})
    assert r.status_code == 200 and r.json()["expected_on"] == soon.isoformat()

    mine = f"/my/shop/items/{item['id']}"
    said = f"орієнтовно {soon:%d.%m.%Y}"
    assert (
        said in parent.get(mine).text and said in admin_client.get(f"/shop/items/{item['id']}").text
    )
    api = parent.get(f"/api/v1{mine}").json()
    assert {s["name"]: s["expected_on"] for s in api["size_rows"]} == {
        "S": None,
        "M": soon.isoformat(),
    }
    assert "stock" not in api and "stock" not in api["size_rows"][0]
    assert _ask(parent, item["id"], athlete_id=first, size="M", quantity=3)["status"] == "new"
    assert "Дата надходження минула" not in admin_client.get("/attention").text

    # The day is over: a family sees no promise, the staff is asked for a new day.
    row = db.get(ShopItem, item["id"])
    assert row is not None
    row.expected_on = over
    db.commit()
    html = parent.get(mine).text
    assert f"{over:%d.%m.%Y}" not in html and "Під замовлення" in html
    assert parent.get(f"/api/v1{mine}").json()["expected_on"] is None
    assert "data-late" in admin_client.get(f"/shop/items/{item['id']}").text
    assert "data-late" in admin_client.get("/shop").text
    attention = admin_client.get("/attention").text
    assert "Дата надходження минула" in attention and f"/shop/items/{item['id']}/stock" in attention
    # Another change of the item is still saved with the old day in the form.
    assert admin_client.patch(url, json={"name": "Рашгард новий"}).status_code == 200
    # The goods came: nobody waits any more.
    _receive(admin_client, item["id"], {"M": 2})
    assert admin_client.get(url).json()["expected_on"] is None
    assert "Дата надходження минула" not in admin_client.get("/attention").text


def test_one_size_to_order(admin_client: TestClient) -> None:
    """Without counting: one size is awaited, another is gone, the rest is there."""
    item = _item(admin_client, availability="in_stock")
    ids = _ids(admin_client, item["id"])
    day = (date.today() + timedelta(days=9)).isoformat()
    base = f"/api/v1/shop/items/{item['id']}/sizes"
    r = admin_client.patch(
        f"{base}/{ids['M']}", json={"availability": "to_order", "expected_on": day}
    )
    assert r.status_code == 200, r.text
    assert admin_client.patch(f"{base}/{ids['L']}", json={"availability": "out"}).status_code == 200
    assert admin_client.patch(f"{base}/{ids['L']}", json={"availability": "x"}).status_code == 422
    assert _states(admin_client, item["id"]) == {"S": "in_stock", "M": "to_order", "L": "out"}
    html = admin_client.get(f"/shop/items/{item['id']}").text
    assert re.search(r'<option value="L" disabled>', html)
    r = _order(admin_client, item["id"], 422, customer="Гість", size="L")
    assert r["errors"] == {"size": "shop.error.size_out"}
    assert _order(admin_client, item["id"], customer="Гість", size="M")


def test_what_a_family_sees_and_may_ask(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    parent, first, _second = _family(app, admin_client, db)
    item = _counted(admin_client, {"S": 2, "M": 0})
    html = parent.get(f"/my/shop/items/{item['id']}").text
    assert (
        'data-size="M" data-state="out"' in html and 'data-size="S" data-state="in_stock"' in html
    )
    assert '<option value="M" disabled>' in html and "Немає" in html
    assert "2 шт." not in html  # how many is the club's own matter
    for body, field in (({"size": "M"}, "size"), ({"size": "S", "quantity": 3}, "quantity")):
        r = _ask(parent, item["id"], 422, athlete_id=first, **body)
        assert list(r["errors"]) == [field]
    order = _ask(parent, item["id"], athlete_id=first, size="S", quantity=2)
    _move(admin_client, order["id"], "ready")
    assert _left(admin_client, item["id"]) == {"S": 0, "M": 0}
    assert "Немає" in parent.get("/my/shop").text
    assert parent.get(f"/shop/items/{item['id']}/stock").status_code in (403, 404)


# ---- pages, rights, clubs ----------------------------------------------------------------


def test_pages_of_the_stock(admin_client: TestClient) -> None:
    token = page_csrf(admin_client, "/shop/items/new")
    form = {
        "csrf_token": token,
        "name": "Рукавиці",
        "category": "gloves",
        "currency": "UAH",
        "sizes": "S, M",
        "availability": "count_to_order",
        "sort_order": "0",
    }
    r = admin_client.post("/shop/items/new", data=form, follow_redirects=False)
    page = r.headers["location"]
    assert r.status_code == 303 and page.endswith("/stock")  # the numbers come next
    item_id = page.split("/")[3]
    ids = _ids(admin_client, item_id)
    r = admin_client.post(
        f"{page}/receive",
        data={
            "csrf_token": token,
            f"number_{ids['S']}": "4",
            f"number_{ids['M']}": "",
            "note": "№ 7",
        },
    )
    assert r.status_code == 200 and "Надходження записано" in r.text and "№ 7" in r.text
    bad = admin_client.post(f"{page}/receive", data={"csrf_token": token})
    assert bad.status_code == 422 and "data-error-summary" in bad.text
    url = f"{page}/sizes/{ids['S']}"
    bad = admin_client.post(f"{url}/correct", data={"csrf_token": token, "number": "3", "was": "4"})
    assert bad.status_code == 422 and "Вкажіть причину" in bad.text
    data = {"csrf_token": token, "number": "3", "was": "4", "note": "Помилка в записі"}
    assert "Залишок виправлено" in admin_client.post(f"{url}/correct", data=data).text
    bad = admin_client.post(url, data={"csrf_token": token, "expected_on": "2001-01-01"})
    assert bad.status_code == 422
    ok = {"csrf_token": token, "name": "S", "availability": "out", "expected_on": ""}
    assert admin_client.post(url, data=ok, follow_redirects=False).status_code == 303
    assert _left(admin_client, item_id) == {"S": 3, "M": 0}
    # The form says which choice it was; the catalogue and the item show the number.
    edit = admin_client.get(f"/shop/items/{item_id}/edit").text
    assert '<option value="count_to_order" selected>' in edit
    assert 'data-stock="3"' in admin_client.get("/shop").text
    # Counting is switched off and on again: the numbers wait.
    admin_client.post(
        f"/shop/items/{item_id}/edit", data={**form, "availability": "in_stock", "is_active": "1"}
    )
    assert _left(admin_client, item_id) == {"S": None, "M": None}
    admin_client.post(f"{page}/count", data={"csrf_token": token})
    assert _left(admin_client, item_id) == {"S": 3, "M": 0}


def test_who_may_change_the_stock(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    item = _counted(admin_client, {"S": 3})
    sid = _ids(admin_client, item["id"])["S"]
    base, api = f"/shop/items/{item['id']}/stock", f"/api/v1/shop/items/{item['id']}"
    set_level(admin_client, seed, "shop.item", "read")
    set_level(admin_client, seed, "shop.order", "write")
    token = page_csrf(coach_client, "/shop")
    assert coach_client.get(base).status_code == 403
    assert "data-stock-link" not in coach_client.get(f"/shop/items/{item['id']}").text
    for path in ("receive", "chart", "count", f"sizes/{sid}", f"sizes/{sid}/correct"):
        assert coach_client.post(f"{base}/{path}", data={"csrf_token": token}).status_code == 403
    assert coach_client.get(f"{api}/stock").status_code == 403
    assert coach_client.post(f"{api}/stock/receive", json={"numbers": {sid: 1}}).status_code == 403
    r = coach_client.put(f"{api}/sizes/{sid}/stock", json={"stock": 9, "reason": "x"})
    assert r.status_code == 403
    assert coach_client.patch(f"{api}/sizes/{sid}", json={"name": "x"}).status_code == 403
    # Whoever hands out goods moves the number through the order all the same.
    home = club(admin_client, "Північ", [seed.coach.id])
    mine = _order(
        coach_client, item["id"], athlete_id=athlete(admin_client, "Свій", home), size="S"
    )
    _move(coach_client, mine["id"], "issued")
    assert _left(admin_client, item["id"]) == {"S": 2}
    set_level(admin_client, seed, "shop.item", "write")
    assert coach_client.get(base).status_code == 200


# ---- the import --------------------------------------------------------------------------

HEAD = "code;name;category;sizes;availability;stock;expected"


def test_import_of_numbers(admin_client: TestClient, db: Session) -> None:
    soon = date.today() + timedelta(days=30)
    rows = (
        f"GLV;Рукавиці;gloves;S, M, L;to_order;S=3, m: 0;{soon:%d.%m.%Y}",
        "CAP;Капа;protection;;in_stock;12;",
        "TEE;Футболка;merch;;in_stock;S=1, XL=2;",
        "OLD;Пояс;belt;A1, A2;in_stock;;",
        "BAD1;Шорти;shorts;S, M;in_stock;5;",
        "BAD2;Шорти;shorts;S, M;in_stock;S=багато;",
        "BAD3;Шорти;shorts;S, M;in_stock;XXL=1;",
    )
    report = _api(admin_client, _csv(*rows, header=HEAD), dry_run=False)
    outcomes = [r["outcome"] for r in report["rows"]]
    assert outcomes == ["create"] * 4 + ["error"] * 3
    assert all("stock" in r["errors"] for r in report["rows"][4:])
    items = {i.code: i for i in db.scalars(select(ShopItem))}
    assert {s.name: s.stock for s in items["GLV"].size_rows} == {"S": 3, "M": 0, "L": 0}
    assert items["GLV"].count_stock and items["GLV"].expected_on == soon
    assert items["CAP"].stock == 12 and items["CAP"].size_list == []
    assert {s.name: s.stock for s in items["TEE"].size_rows} == {"S": 1, "XL": 2}
    assert items["OLD"].count_stock is False

    # The same file again changes nothing; a new number is shown and written with a reason.
    again = _api(admin_client, _csv(*rows[:4], header=HEAD), dry_run=False)
    assert again["summary"]["same"] == 4
    fresh = _csv("CAP;Капа;protection;;in_stock;10;", header=HEAD)
    preview = _api(admin_client, fresh)["rows"][0]
    assert preview["changes"] == [{"field": "stock", "old": "12", "new": "10"}]
    _api(admin_client, fresh, dry_run=False)
    assert _kinds(admin_client, items["CAP"].id)[0] == ("corrected", -2, 10)
    # A file of before, without the columns: the numbers stay.
    old = _csv("CAP;Капа одношарова;protection;in_stock", header="code;name;category;availability")
    assert _api(admin_client, old, dry_run=False)["summary"]["update"] == 1
    assert _left(admin_client, items["CAP"].id) == {"": 10}
    # Counting is given up by the file.
    off = _csv("CAP;Капа одношарова;protection;;in_stock;ні;", header=HEAD)
    _api(admin_client, off, dry_run=False)
    assert _left(admin_client, items["CAP"].id) == {"": None}


def _hidden(html: str, name: str) -> str:
    found = re.search(rf'name="{name}" value="([^"]*)"', html)
    assert found, name
    return unescape(found.group(1))


def test_import_keeps_what_was_given_out_after_the_preview(
    admin_client: TestClient, db: Session
) -> None:
    glv = _counted(admin_client, {"S": 5, "M": 5}, name="Рукавиці", code="GLV")
    bag = _counted(admin_client, {"S": 2}, name="Сумка", code="BAG")
    data = _csv(
        "GLV;Рукавиці;gloves;S, M;in_stock;S=9, M=5;",
        "BAG;Сумка;merch;S;in_stock;S=7;",
        header=HEAD,
    )
    token = page_csrf(admin_client, "/shop/import")
    form = {"csrf_token": token}
    r = admin_client.post("/shop/import", data=form, files={"file": ("c.csv", data, "text/csv")})
    payload, seen = _hidden(r.text, "payload"), _hidden(r.text, "seen")
    assert json.loads(seen) == {"GLV": {"S": 5, "M": 5}, "BAG": {"S": 2}}
    order = _order(admin_client, glv["id"], customer="Гість", size="S", quantity=1)
    _move(admin_client, order["id"], "issued")
    apply = form | {"payload": payload, "commit": "1"}
    r = admin_client.post("/shop/import", data=apply | {"seen": seen})
    assert r.status_code == 200
    assert 'id="import-done"' in r.text and 'id="import-changed"' in r.text
    assert _left(admin_client, glv["id"]) == {"S": 4, "M": 5}  # as it was given out
    assert _left(admin_client, bag["id"]) == {"S": 7}
    # The second look shows the number of now, and then it is applied.
    r = admin_client.post("/shop/import", data=form | {"payload": _hidden(r.text, "payload")})
    assert "S: 4" in r.text and 'id="import-commit"' in r.text
    r = admin_client.post("/shop/import", data=apply | {"seen": _hidden(r.text, "seen")})
    assert 'id="import-changed"' not in r.text
    assert _left(admin_client, glv["id"]) == {"S": 9, "M": 5}


@pytest.mark.parametrize("seen", ["", "[]", "{", '{"GLV": 5}', '{"GLV": {"S": 4}}'])
def test_import_that_saw_nothing_replaces_no_number(admin_client: TestClient, seen: str) -> None:
    glv = _counted(admin_client, {"S": 5}, name="Рукавиці", code="GLV")
    data = _csv("GLV;Рукавиці;gloves;S;in_stock;S=9;", header=HEAD)
    payload = base64.b64encode(data).decode()
    token = page_csrf(admin_client, "/shop/import")
    r = admin_client.post(
        "/shop/import",
        data={"csrf_token": token, "payload": payload, "commit": "1", "seen": seen},
    )
    assert r.status_code == 200 and 'id="import-done"' not in r.text
    assert 'id="import-changed"' in r.text
    assert _left(admin_client, glv["id"]) == {"S": 5}


def test_import_by_the_api_can_say_what_it_saw(admin_client: TestClient) -> None:
    glv = _counted(admin_client, {"S": 5}, name="Рукавиці", code="GLV")
    data = _csv("GLV;Рукавиці;gloves;S;in_stock;S=9;", header=HEAD)
    seen = json.dumps(_api(admin_client, data)["stock_seen"])
    _receive(admin_client, glv["id"], {"S": 1})
    r = admin_client.post(
        "/api/v1/shop/import",
        params={"dry_run": "false"},
        data={"stock_seen": seen},
        files={"file": ("c.csv", data, "text/csv")},
    )
    assert r.json()["rows"][0]["outcome"] == "changed" and not r.json()["committed"]
    assert _left(admin_client, glv["id"]) == {"S": 6}


def test_import_knows_a_size_in_other_letters(admin_client: TestClient) -> None:
    glv = _counted(admin_client, {"S": 5, "M": 5}, name="Рукавиці", code="GLV")
    data = _csv("GLV;Рукавиці;gloves;s, m;in_stock;s=9, m=5;", header=HEAD)
    report = _api(admin_client, data)
    assert report["stock_seen"] == {"GLV": {"S": 5, "M": 5}}
    order = _order(admin_client, glv["id"], customer="Гість", size="S")
    _move(admin_client, order["id"], "issued")
    r = admin_client.post(
        "/api/v1/shop/import",
        params={"dry_run": "false"},
        data={"stock_seen": json.dumps(report["stock_seen"])},
        files={"file": ("c.csv", data, "text/csv")},
    )
    assert r.json()["rows"][0]["outcome"] == "changed"
    assert _left(admin_client, glv["id"]) == {"S": 4, "M": 5}


def test_import_of_a_code_that_was_new(admin_client: TestClient) -> None:
    data = _csv("NEW;Моє;other;;in_stock;;", header=HEAD)
    seen = _api(admin_client, data)["stock_seen"]
    assert seen == {"NEW": {}}
    theirs = _item(admin_client, "Чуже", code="NEW", sizes=[])
    r = admin_client.post(
        "/api/v1/shop/import",
        params={"dry_run": "false"},
        data={"stock_seen": json.dumps(seen)},
        files={"file": ("c.csv", data, "text/csv")},
    )
    assert r.json()["rows"][0]["outcome"] == "changed"
    assert admin_client.get(f"/api/v1/shop/items/{theirs['id']}").json()["name"] == "Чуже"


def test_import_shows_what_it_understood(admin_client: TestClient) -> None:
    rows = _api(
        admin_client,
        _csv("A;Одне;other;;in_stock;S=3 M=5;", "B;Два;other;;in_stock;S=3, M=5;", header=HEAD),
    )["rows"]
    assert rows[0]["errors"] == {"stock": "shop.import.error.stock"}
    assert [c["new"] for c in rows[1]["changes"]] == ["S, M", "S: 3", "M: 5"]


def test_the_day_is_over_when_the_goods_are_here(admin_client: TestClient) -> None:
    soon = (date.today() + timedelta(days=30)).isoformat()
    item = _counted(
        admin_client, {"M": 0, "L": 1}, code="KIM", availability="to_order", expected_on=soon
    )
    assert item["expected_on"] == soon
    # A size that is not awaited does not hold the day.
    r = admin_client.patch(
        f"/api/v1/shop/items/{item['id']}/sizes/{_ids(admin_client, item['id'])['L']}",
        json={"availability": "out"},
    )
    assert r.status_code == 200
    order = _order(admin_client, item["id"], customer="Гість", size="L")
    _move(admin_client, order["id"], "issued")
    _receive(admin_client, item["id"], {"M": 2})
    url = f"/api/v1/shop/items/{item['id']}"
    assert admin_client.get(url).json()["expected_on"] is None
    # The same when the goods come with the file.
    admin_client.patch(url, json={"expected_on": soon})
    ids = _ids(admin_client, item["id"])
    admin_client.patch(f"{url}/sizes/{ids['L']}", json={"expected_on": soon})
    head = "code;name;category;sizes;availability;stock"
    line = "KIM;Кімоно;kimono;M, L;to_order;M=2, L=6"
    report = _api(admin_client, _csv(line, header=head), dry_run=False)
    assert report["committed"], report
    row = admin_client.get(url).json()
    assert row["expected_on"] is None and {s["expected_on"] for s in row["size_rows"]} == {None}


def test_a_return_when_the_sizes_are_others_now(admin_client: TestClient) -> None:
    one = _counted(admin_client, {"": 2})
    order = _order(admin_client, one["id"], customer="Гість")
    _move(admin_client, order["id"], "ready")
    ids = _ids(admin_client, one["id"])
    url = f"/api/v1/shop/items/{one['id']}"
    r = admin_client.put(f"{url}/sizes/{ids['']}/stock", json={"stock": 0, "reason": "x"})
    assert r.status_code == 200, r.text
    assert admin_client.patch(url, json={"sizes": ["S", "M"]}).status_code == 200
    _move(admin_client, order["id"], "cancelled")
    assert _left(admin_client, one["id"]) == {"S": 0, "M": 0}
    assert _kinds(admin_client, one["id"])[0] == ("unplaced", 0, 0)
    assert "Додайте вручну" in admin_client.get(f"/shop/items/{one['id']}/stock").text
    # The other way round the goods are the only size there is.
    two = _counted(admin_client, {"S": 1})
    order = _order(admin_client, two["id"], customer="Гість", size="S")
    _move(admin_client, order["id"], "ready")
    admin_client.patch(f"/api/v1/shop/items/{two['id']}", json={"sizes": []})
    _move(admin_client, order["id"], "cancelled")
    assert _left(admin_client, two["id"]) == {"": 1}


def _form(client: TestClient, item_id: str) -> dict[str, str]:
    """The form of an item as a browser would send it."""
    html = client.get(f"/shop/items/{item_id}/edit").text
    return {
        "csrf_token": page_csrf(client, f"/shop/items/{item_id}/edit"),
        "seen": _hidden(html, "seen"),
        "name": "Рукавиці",
        "category": "gloves",
        "currency": "UAH",
        "availability": "to_order",
        "sizes": "S, M",
        "is_active": "1",
        "sort_order": "0",
    }


def test_an_old_form_does_not_undo_the_counting(admin_client: TestClient) -> None:
    item = _item(admin_client, "Рукавиці", sizes=["S", "M"], availability="to_order")
    url = f"/shop/items/{item['id']}"
    form = _form(admin_client, item["id"])
    admin_client.post(f"{url}/stock/count", data={"csrf_token": form["csrf_token"]})
    _receive(admin_client, item["id"], {"S": 4})
    r = admin_client.post(f"{url}/edit", data=form | {"price": "777"})
    assert r.status_code == 422 and "уже нинішні значення" in r.text and "777" in r.text
    assert _left(admin_client, item["id"]) == {"S": 4, "M": 0}
    # The form that came back is the one of now.
    again = form | {"price": "777", "seen": _hidden(r.text, "seen")}
    again["availability"] = "count_to_order"
    r = admin_client.post(f"{url}/edit", data=again, follow_redirects=False)
    assert r.status_code == 303 and _left(admin_client, item["id"]) == {"S": 4, "M": 0}


def test_a_size_with_something_recorded_goes_only_when_said(admin_client: TestClient) -> None:
    item = _item(admin_client, "Рукавиці", sizes=["S", "M"], availability="to_order")
    size = _ids(admin_client, item["id"])["M"]
    api = f"/api/v1/shop/items/{item['id']}/sizes/{size}"
    assert admin_client.patch(api, json={"height": "160-170"}).status_code == 200
    url = f"/shop/items/{item['id']}/edit"
    form = _form(admin_client, item["id"])
    r = admin_client.post(url, data=form | {"sizes": "S, L"})
    assert r.status_code == 422 and 'name="sizes_drop"' in r.text
    assert set(_ids(admin_client, item["id"])) == {"S", "M"}
    r = admin_client.post(url, data=form | {"sizes": "S, L", "sizes_drop": "1"})
    assert r.status_code == 200 and set(_ids(admin_client, item["id"])) == {"S", "L"}


def test_receiving_for_a_size_just_taken_off(admin_client: TestClient) -> None:
    item = _counted(admin_client, {"S": 1}, sizes=["S", "M"])
    ids = _ids(admin_client, item["id"])
    admin_client.patch(f"/api/v1/shop/items/{item['id']}", json={"sizes": ["S"]})
    url = f"/shop/items/{item['id']}/stock"
    data = {"csrf_token": page_csrf(admin_client, url)}
    data |= {f"number_{ids['S']}": "7", f"number_{ids['M']}": "2"}
    r = admin_client.post(f"{url}/receive", data=data)
    assert r.status_code == 422 and 'value="7"' in r.text
    assert _left(admin_client, item["id"]) == {"S": 1}


def test_a_renamed_size_is_not_asked_for_twice(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    parent, first, _second = _family(app, admin_client, db)
    item = _item(admin_client, sizes=["S"])
    _ask(parent, item["id"], athlete_id=first, size="S")
    size = _ids(admin_client, item["id"])["S"]
    admin_client.patch(f"/api/v1/shop/items/{item['id']}/sizes/{size}", json={"name": "Small"})
    r = _ask(parent, item["id"], 422, athlete_id=first, size="Small")
    assert r["errors"] == {"item_id": "shop.cabinet.error.duplicate"}


def test_import_does_not_drop_a_size_with_goods(admin_client: TestClient) -> None:
    first = _csv("GLV;Рукавиці;gloves;S, M;in_stock;S=3, M=1;", header=HEAD)
    _api(admin_client, first, dry_run=False)
    r = _api(admin_client, _csv("GLV;Рукавиці;gloves;S;in_stock;S=3;", header=HEAD))
    assert r["rows"][0]["errors"] == {"sizes": "shop.error.size_has_stock"}


@pytest.mark.parametrize("path", ["", "?show=all"])
def test_no_query_per_item(admin_client: TestClient, path: str, db: Session) -> None:
    from sqlalchemy import event

    def count() -> int:
        seen = []
        engine = get_db().engine

        def on(*_a: Any) -> None:
            seen.append(1)

        event.listen(engine, "after_cursor_execute", on)
        try:
            assert admin_client.get(f"/shop{path}").status_code == 200
        finally:
            event.remove(engine, "after_cursor_execute", on)
        return len(seen)

    _counted(admin_client, {"S": 1}, name="Перший")
    one = count()
    for n in range(8):
        _counted(admin_client, {"S": 1, "M": 2}, name=f"Товар {n}")
    assert count() <= one + 1


def test_old_orders_find_their_size(admin_client: TestClient, db: Session) -> None:
    """An order of before the rows has only the name of its size."""
    item = _counted(admin_client, {"S": 3})
    made = _order(admin_client, item["id"], customer="Гість", size="S")
    row = db.get(ShopOrder, made["id"])
    assert row is not None and row.size_id == db.scalar(select(ShopSize.id))
    row.size_id = None
    db.commit()
    _move(admin_client, made["id"], "ready")
    assert _left(admin_client, item["id"]) == {"S": 2}
