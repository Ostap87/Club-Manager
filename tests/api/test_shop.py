"""Shop: the catalogue (items, photos, taking an item off it), order requests and their
statuses, what a coach sees and may do, the home page fact."""

from __future__ import annotations

import io
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.money import parse_money
from app.core.storage import get_storage
from app.modules.shop.models import ShopItem
from tests.api.conftest_b import athlete, club, disable_module
from tests.api.test_admin import set_level
from tests.conftest import Seed, page_csrf


def _png(size: tuple[int, int] = (300, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buf, "PNG")
    return buf.getvalue()


def _item(
    client: TestClient, name: str = "Рашгард клубний", expect: int = 201, **over: Any
) -> dict:
    body = {"name": name, "category": "rashguard", "price": "950", "sizes": ["S", "M", "L"]}
    r = client.post("/api/v1/shop/items", json={**body, **over})
    assert r.status_code == expect, r.text
    return dict(r.json())


def _order(client: TestClient, item_id: str, expect: int = 201, **over: Any) -> dict:
    r = client.post("/api/v1/shop/orders", json={"item_id": item_id, **over})
    assert r.status_code == expect, r.text
    return dict(r.json())


def _orders(client: TestClient, **params: Any) -> list[dict]:
    r = client.get("/api/v1/shop/orders", params=params)
    assert r.status_code == 200, r.text
    return list(r.json())


# ---- catalogue ------------------------------------------------------------------------


def test_catalogue_items(admin_client: TestClient) -> None:
    assert admin_client.get("/api/v1/shop/items").json() == []
    assert "data-empty-actions" in admin_client.get("/shop").text
    item = _item(admin_client, description="З логотипом", availability="in_stock")
    assert item["price"] == "950.00" and item["currency"] == "UAH"
    assert item["sizes"] == ["S", "M", "L"] and item["is_active"] is True
    assert item["photo_url"] is None
    belt = _item(admin_client, "Пояс", category="belt", price="", sizes=[], sort_order=5)
    assert belt["price"] is None and belt["sizes"] == []

    # The catalogue page: both items, the category filter, the price or "ask".
    html = admin_client.get("/shop").text
    assert html.count("data-shop-item=") == 2 and "950" in html and "Ціну уточнюйте" in html
    # By the order given, then by name.
    first, second = (html.index(f'data-shop-item="{i["id"]}"') for i in (item, belt))
    assert first < second
    only = admin_client.get("/shop?category=belt").text
    assert only.count("data-shop-item=") == 1 and "Пояс" in only
    assert [i["name"] for i in admin_client.get("/api/v1/shop/items?category=belt").json()] == [
        "Пояс"
    ]
    page = admin_client.get(f"/shop/items/{item['id']}").text
    assert "З логотипом" in page and "data-order-form" in page and "data-size-table" in page
    assert [n for n in "SML" if f'data-size="{n}"' in page] == ["S", "M", "L"]

    # A partial change keeps the rest; "" clears the price.
    url = f"/api/v1/shop/items/{item['id']}"
    r = admin_client.patch(url, json={"price": "1 200,50", "sizes": ["s", " M ", "M", "XL"]})
    assert r.status_code == 200, r.text
    assert r.json()["price"] == "1200.50" and r.json()["sizes"] == ["s", "M", "XL"]
    assert r.json()["description"] == "З логотипом" and r.json()["availability"] == "in_stock"
    assert admin_client.patch(url, json={"price": ""}).json()["price"] is None

    # Taken off the catalogue: gone for a reader, still there for those who manage it.
    assert admin_client.patch(url, json={"is_active": False}).json()["is_active"] is False
    assert [i["name"] for i in admin_client.get("/api/v1/shop/items").json()] == ["Пояс"]
    both = admin_client.get("/api/v1/shop/items?inactive=true").json()
    assert len(both) == 2
    assert admin_client.get("/shop").text.count("data-shop-item=") == 1
    assert admin_client.get("/shop?show=all").text.count("data-shop-item=") == 2


def test_item_validation(admin_client: TestClient) -> None:
    def bad(field: str, **over: Any) -> None:
        r = admin_client.post(
            "/api/v1/shop/items", json={"name": "Капа", "category": "protection", **over}
        )
        assert r.status_code == 422 and field in r.json()["errors"], r.text

    bad("name", name=" ")
    bad("name", name="x" * 161)
    bad("category", category="cars")
    bad("price", price="багато")
    bad("price", price="-5")
    bad("currency", currency="BTC")
    bad("sizes", sizes=["x" * 21])
    bad("sizes", sizes=[str(n) for n in range(21)])
    bad("sizes", sizes=[f"{n:02d}" + "x" * 18 for n in range(20)])  # more than the column holds
    bad("price", price="1e30")
    bad("price", price="9" * 30)
    bad("availability", availability="soon")
    bad("sort_order", sort_order=-1)
    bad("description", description="x" * 2001)


def test_item_photo(admin_client: TestClient, db: Session, settings: Settings) -> None:
    item = _item(admin_client)
    url = f"/api/v1/shop/items/{item['id']}/photo"
    r = admin_client.put(url, files={"file": ("a.png", _png(), "image/png")})
    assert r.status_code == 200, r.text
    photo, thumb = r.json()["photo_url"], r.json()["thumb_url"]
    assert photo and thumb and thumb.endswith("size=thumb")
    full = admin_client.get(photo)
    assert full.status_code == 200 and full.headers["content-type"] == "image/jpeg"
    with Image.open(io.BytesIO(full.content)) as img:
        assert img.size[0] == img.size[1]  # cut to a square
        with Image.open(io.BytesIO(admin_client.get(thumb).content)) as small:
            assert small.size[0] == small.size[1] and small.size[0] <= img.size[0]
    assert f'src="{thumb.replace("&", "&amp;")}"' in admin_client.get("/shop").text
    # Not an image.
    r = admin_client.put(url, files={"file": ("a.txt", b"hello", "text/plain")})
    assert r.status_code == 422 and "photo" in r.json()["errors"]
    # A new photo replaces the files of the old one; removing leaves none.
    storage = get_storage(settings)
    old = db.execute(select(ShopItem.photo_key, ShopItem.photo_thumb_key)).one()
    assert all(storage.exists(k) for k in old)
    admin_client.put(url, files={"file": ("b.png", _png((100, 100)), "image/png")})
    db.expire_all()
    new = db.execute(select(ShopItem.photo_key, ShopItem.photo_thumb_key)).one()
    assert set(new).isdisjoint(old) and all(storage.exists(k) for k in new)
    assert not any(storage.exists(k) for k in old)
    assert admin_client.delete(url).json()["photo_url"] is None
    assert not any(storage.exists(k) for k in new)
    assert admin_client.get(f"/shop/items/{item['id']}/photo").status_code == 404


def test_item_web_forms(admin_client: TestClient) -> None:
    token = page_csrf(admin_client, "/shop/items/new")
    form = {
        "csrf_token": token,
        "name": "Клубна футболка",
        "category": "merch",
        "price": "450",
        "currency": "UAH",
        "sizes": "S, M; L",
        "availability": "in_stock",
        "sort_order": "0",
    }
    files = {"photo": ("t.png", _png(), "image/png")}
    r = admin_client.post("/shop/items/new", data=form, files=files, follow_redirects=False)
    assert r.status_code == 303, r.text
    url = r.headers["location"]
    got = admin_client.get(f"/api/v1{url}").json()
    assert got["sizes"] == ["S", "M", "L"] and got["photo_url"] and got["price"] == "450.00"

    wrong = admin_client.post("/shop/items/new", data={**form, "price": "дорого"})
    assert wrong.status_code == 422 and "Вкажіть ціну числом" in wrong.text
    assert 'value="Клубна футболка"' in wrong.text
    assert "data-error-summary" in wrong.text and 'href="#f-price"' in wrong.text
    assert 'aria-invalid="true" aria-describedby="price-error"' in wrong.text
    assert 'id="price-error"' in wrong.text

    # Edit: the form shows the price as it is typed; the unticked box takes the item off.
    edit = admin_client.get(f"{url}/edit").text
    assert 'value="450,00"' in edit and "photo_remove" in edit
    r = admin_client.post(
        f"{url}/edit", data={**form, "price": "", "photo_remove": "1"}, follow_redirects=False
    )
    assert r.status_code == 303
    got = admin_client.get(f"/api/v1{url}").json()
    assert got["is_active"] is False and got["price"] is None and got["photo_url"] is None


# ---- orders ---------------------------------------------------------------------------


def test_order_request_and_its_way(admin_client: TestClient) -> None:
    home = club(admin_client, "Північ")
    a = athlete(admin_client, "Покупець", home)
    item = _item(admin_client)
    order = _order(admin_client, item["id"], athlete_id=a, size="M", quantity=2, note="синій")
    assert order["status"] == "new" and order["paid"] is False
    assert order["item_name"] == "Рашгард клубний" and order["athlete_name"].startswith("Покупець")
    assert order["price"] == "950.00" and order["total"] == "1900.00"
    guest = _order(admin_client, item["id"], customer="  Мама   Олега ", size="S")
    assert guest["customer"] == "Мама Олега" and guest["athlete_id"] is None

    # The price in the order is the one agreed: a later change of the item does not touch it.
    admin_client.patch(f"/api/v1/shop/items/{item['id']}", json={"price": "1100"})
    assert _orders(admin_client)[1]["price"] == "950.00"

    def bad(field: str, **over: Any) -> None:
        r = admin_client.post(
            "/api/v1/shop/orders",
            json={"item_id": item["id"], "athlete_id": a, "size": "M", **over},
        )
        assert r.status_code == 422 and field in r.json()["errors"], r.text

    bad("size", size="XXL")
    bad("size", size=None)
    bad("quantity", quantity=0)
    bad("quantity", quantity=100)
    bad("athlete_id", athlete_id="nope")
    bad("athlete_id", athlete_id=None)  # nobody named
    bad("note", note="x" * 501)
    _order(admin_client, "nope", 404, athlete_id=a)

    # Statuses and the tabs of the orders page.
    url = f"/api/v1/shop/orders/{order['id']}"
    r = admin_client.patch(url, json={"status": "ordered", "paid": True})
    assert r.status_code == 200 and (r.json()["status"], r.json()["paid"]) == ("ordered", True)
    assert r.json()["note"] == "синій"
    assert admin_client.patch(url, json={"status": "lost"}).status_code == 422
    assert [o["id"] for o in _orders(admin_client, status="new")] == [guest["id"]]
    assert len(_orders(admin_client, status="open")) == 2
    admin_client.patch(url, json={"status": "issued"})
    assert [o["id"] for o in _orders(admin_client, status="open")] == [guest["id"]]
    page = admin_client.get("/shop/orders").text
    assert page.count("data-shop-order=") == 1 and "Мама Олега" in page
    assert admin_client.get("/shop/orders?status=issued").text.count("data-shop-order=") == 1
    assert admin_client.get("/shop/orders?status=all").text.count("data-shop-order=") == 2
    assert admin_client.get("/shop/orders?status=nonsense").status_code == 200

    # An item that is out or off the catalogue takes no new requests; old ones stay.
    admin_client.patch(f"/api/v1/shop/items/{item['id']}", json={"availability": "out"})
    assert "data-order-form" not in admin_client.get(f"/shop/items/{item['id']}").text
    _order(admin_client, item["id"], 422, athlete_id=a, size="M")
    admin_client.patch(
        f"/api/v1/shop/items/{item['id']}", json={"availability": "to_order", "is_active": False}
    )
    _order(admin_client, item["id"], 422, athlete_id=a, size="M")
    assert len(_orders(admin_client)) == 2


def test_order_web_form_and_status_form(admin_client: TestClient) -> None:
    home = club(admin_client, "Північ")
    a = athlete(admin_client, "Покупець", home)
    item = _item(admin_client, "Капа", category="protection", sizes=[])
    page = admin_client.get(f"/shop/items/{item['id']}")
    assert 'name="size"' not in page.text  # one size: nothing to choose
    token = page_csrf(admin_client, f"/shop/items/{item['id']}")
    url = f"/shop/items/{item['id']}/order"
    nobody = admin_client.post(url, data={"csrf_token": token, "quantity": "1"})
    assert nobody.status_code == 422 and "для кого замовлення" in nobody.text
    r = admin_client.post(
        url, data={"csrf_token": token, "athlete_id": a, "quantity": "3"}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"] == "/shop/orders"
    order = _orders(admin_client)[0]
    assert order["quantity"] == 3 and order["size"] is None

    r = admin_client.post(
        f"/shop/orders/{order['id']}",
        data={"csrf_token": token, "status": "ready", "paid": "1", "tab": "new"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == "/shop/orders?status=new"
    got = _orders(admin_client)[0]
    assert (got["status"], got["paid"]) == ("ready", True)
    # The unticked box means "not paid".
    admin_client.post(f"/shop/orders/{order['id']}", data={"csrf_token": token, "status": "ready"})
    assert _orders(admin_client)[0]["paid"] is False


# ---- access ---------------------------------------------------------------------------


def test_coach_levels_and_scope(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    mine = club(admin_client, "Мій", [seed.coach.id])
    foreign = club(admin_client, "Чужий")
    own = athlete(admin_client, "Свій", mine)
    other = athlete(admin_client, "Чужий", foreign)
    item = _item(admin_client)
    hidden = _item(admin_client, "Знятий", is_active=False)
    theirs = _order(admin_client, item["id"], athlete_id=other, size="M")
    ours = _order(admin_client, item["id"], athlete_id=own, size="S")
    guest = _order(admin_client, item["id"], customer="Гість", size="L")

    # No access by default.
    assert 'href="/shop"' not in coach_client.get("/?home=1").text
    assert coach_client.get("/shop").status_code == 403
    assert coach_client.get("/api/v1/shop/items").status_code == 403

    # The catalogue to read: no managing, no ordering, no orders.
    set_level(admin_client, seed, "shop.item", "read")
    html = coach_client.get("/shop").text
    assert html.count("data-shop-item=") == 1 and 'href="/shop/items/new"' not in html
    assert 'href="/shop/orders"' not in html
    assert coach_client.get("/shop?show=all").text.count("data-shop-item=") == 1
    assert len(coach_client.get("/api/v1/shop/items?inactive=true").json()) == 1
    assert coach_client.get(f"/shop/items/{hidden['id']}").status_code == 404
    assert coach_client.get(f"/api/v1/shop/items/{hidden['id']}").status_code == 404
    assert "data-order-form" not in coach_client.get(f"/shop/items/{item['id']}").text
    assert coach_client.get("/shop/items/new").status_code == 403
    _item(coach_client, "Своє", 403)
    assert (
        coach_client.patch(f"/api/v1/shop/items/{item['id']}", json={"name": "x"}).status_code
        == 403
    )
    assert coach_client.get("/shop/orders").status_code == 403
    _order(coach_client, item["id"], 403, athlete_id=own, size="M")

    # Orders to read: those of the coach's athletes only.
    set_level(admin_client, seed, "shop.order", "read")
    assert [o["id"] for o in _orders(coach_client)] == [ours["id"]]
    page = coach_client.get("/shop/orders").text
    assert (
        page.count("data-shop-order=") == 1 and "<select" not in page.split("data-shop-orders")[1]
    )
    assert (
        coach_client.patch(f"/api/v1/shop/orders/{ours['id']}", json={"paid": True}).status_code
        == 403
    )

    # Orders to write: for own athletes and for named people; own requests are visible.
    set_level(admin_client, seed, "shop.order", "write")
    _order(coach_client, item["id"], 422, athlete_id=other, size="M")
    made = _order(coach_client, item["id"], customer="Тато Івана", size="M")
    assert {o["id"] for o in _orders(coach_client)} == {ours["id"], made["id"]}
    assert (
        coach_client.patch(
            f"/api/v1/shop/orders/{ours['id']}", json={"status": "ready"}
        ).status_code
        == 200
    )
    for foreign_order in (theirs, guest):
        r = coach_client.patch(f"/api/v1/shop/orders/{foreign_order['id']}", json={"paid": True})
        assert r.status_code == 404
    token = page_csrf(coach_client, "/shop/orders")
    r = coach_client.post(
        f"/shop/orders/{theirs['id']}", data={"csrf_token": token, "status": "issued"}
    )
    assert r.status_code == 404
    # The form on the item's page offers the coach's athletes only.
    form = coach_client.get(f"/shop/items/{item['id']}").text
    assert f'value="{own}"' in form and f'value="{other}"' not in form

    # Managing the catalogue is its own level.
    set_level(admin_client, seed, "shop.item", "write")
    assert _item(coach_client, "Шорти", category="shorts")["name"] == "Шорти"
    assert coach_client.get(f"/shop/items/{hidden['id']}").status_code == 200


def test_home_fact_and_module_switch(admin_client: TestClient) -> None:
    def fact() -> str:
        html = admin_client.get("/").text
        if 'data-home-fact="shop_new_orders"' not in html:
            return ""
        start = html.index('data-home-fact="shop_new_orders"')
        return html[start : html.index("</li>", start)]

    assert fact() == ""
    item = _item(admin_client)
    first = _order(admin_client, item["id"], customer="Гість", size="M")
    _order(admin_client, item["id"], customer="Гість", size="L")
    assert ">2<" in fact() and "/shop/orders?status=new" in fact()
    # No athlete in the club yet: the card says so, and the guests' orders still show.
    assert 'data-home-empty="no_athletes"' in admin_client.get("/").text
    admin_client.patch(f"/api/v1/shop/orders/{first['id']}", json={"status": "ordered"})
    assert ">1<" in fact()

    disable_module(admin_client, "shop")
    assert admin_client.get("/shop").status_code == 404
    assert admin_client.get("/api/v1/shop/orders").status_code == 404
    assert fact() == "" and 'href="/shop"' not in admin_client.get("/").text


def test_free_item_and_number_prices(admin_client: TestClient) -> None:
    assert parse_money(0) == 0 and parse_money("-0") == 0 and str(parse_money("-0")) == "0.00"
    assert parse_money("1e30") is None and parse_money(None) is None
    free = _item(admin_client, "Наліпка", category="merch", price="0", sizes=[])
    assert free["price"] == "0.00"
    url = f"/api/v1/shop/items/{free['id']}"
    # A free item stays editable: the stored price is not read as "no price".
    renamed = admin_client.patch(url, json={"name": "Наліпка клубна"})
    assert renamed.status_code == 200 and renamed.json()["price"] == "0.00", renamed.text
    assert admin_client.patch(url, json={"is_active": False}).status_code == 200
    # A JSON number is a price as well.
    assert admin_client.patch(url, json={"price": 25.5}).json()["price"] == "25.50"
    assert _item(admin_client, "Значок", category="merch", price=40, sizes=[])["price"] == "40.00"
    # Unknown filter values are refused by the API.
    assert admin_client.get("/api/v1/shop/items?category=cars").status_code == 422
    assert admin_client.get("/api/v1/shop/orders?status=lost").status_code == 422
    assert admin_client.get("/api/v1/shop/orders?limit=0").status_code == 422


def test_orders_need_the_catalogue(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    """Orders are a part of the catalogue: with ``shop.order`` alone nothing opens and
    nothing about an item leaks through the order form."""
    home = club(admin_client, "Північ", [seed.coach.id])
    a = athlete(admin_client, "Свій", home)
    item = _item(admin_client)
    _order(admin_client, item["id"], athlete_id=a, size="M")
    set_level(admin_client, seed, "shop.order", "write")
    assert coach_client.get("/shop/orders").status_code == 403
    assert coach_client.get("/api/v1/shop/orders").status_code == 403
    _order(coach_client, item["id"], 403, athlete_id=a, size="M")
    token = page_csrf(coach_client, "/")
    r = coach_client.post(f"/shop/items/{item['id']}/order", data={"csrf_token": token})
    assert r.status_code == 403 and "Рашгард" not in r.text
    assert 'data-home-fact="shop_new_orders"' not in coach_client.get("/?home=1").text
    set_level(admin_client, seed, "shop.item", "read")
    assert coach_client.get("/shop/orders").status_code == 200
    assert 'data-home-fact="shop_new_orders"' in coach_client.get("/?home=1").text


def test_order_rows_follow_what_the_viewer_may_open(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home, other = club(admin_client, "Північ", [seed.coach.id]), club(admin_client, "Південь")
    a = athlete(admin_client, "Мандрівник", home)
    item = _item(admin_client)
    set_level(admin_client, seed, "shop.item", "read")
    set_level(admin_client, seed, "shop.order", "write")
    recorded = _order(coach_client, item["id"], athlete_id=a, size="M")
    by_admin = _order(admin_client, item["id"], athlete_id=a, size="S")
    assert {o["id"] for o in _orders(coach_client)} == {recorded["id"], by_admin["id"]}

    # The item is taken off the catalogue: the coach's row no longer links to its page.
    link = f'href="/shop/items/{item["id"]}"'
    assert link in coach_client.get("/shop/orders").text
    admin_client.patch(f"/api/v1/shop/items/{item['id']}", json={"is_active": False})
    assert link not in coach_client.get("/shop/orders").text
    assert link in admin_client.get("/shop/orders").text

    # The athlete moves to a club the coach does not train: the coach keeps the order
    # they recorded, without the name, and loses the other one.
    moved = admin_client.patch(f"/api/v1/athletes/{a}", json={"member_club": other})
    assert moved.status_code == 200, moved.text
    left = _orders(coach_client)
    assert [o["id"] for o in left] == [recorded["id"]] and left[0]["athlete_name"] is None
    assert "Мандрівник" not in coach_client.get("/shop/orders").text

    # In the recycle bin: the administrator still reads whose order it is.
    assert admin_client.delete(f"/api/v1/athletes/{a}").status_code in (200, 204)
    names = {o["athlete_name"] for o in _orders(admin_client)}
    assert len(names) == 1 and next(iter(names)).startswith("Мандрівник")


def test_sold_out_while_the_page_was_open(admin_client: TestClient) -> None:
    item = _item(admin_client, sizes=[])
    token = page_csrf(admin_client, f"/shop/items/{item['id']}")
    admin_client.patch(f"/api/v1/shop/items/{item['id']}", json={"availability": "out"})
    r = admin_client.post(
        f"/shop/items/{item['id']}/order",
        data={"csrf_token": token, "customer": "Гість", "quantity": "1"},
    )
    assert r.status_code == 200 and "зараз не можна замовити" in r.text
    assert _orders(admin_client) == []


def test_empty_filters_lead_back(admin_client: TestClient) -> None:
    item = _item(admin_client)
    _order(admin_client, item["id"], customer="Гість", size="S")
    page = admin_client.get("/shop/orders?status=issued").text
    assert 'href="/shop/orders?status=all"' in page and "data-empty-reset" in page
    cat = admin_client.get("/shop?category=belt").text
    assert "data-empty-reset" in cat and "Усі товари" in cat
