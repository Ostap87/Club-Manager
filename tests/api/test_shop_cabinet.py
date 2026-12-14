"""The shop in the personal cabinet: the active catalogue, order requests for one's own
athletes only, the account's own requests, the limits, and what stays closed."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import User
from app.modules.shop.models import ShopOrder
from tests.api.conftest_b import disable_module
from tests.api.test_portal import _account, _athlete, _born, _invite, _join, _link
from tests.conftest import page_csrf


def _item(admin: TestClient, name: str = "Рашгард", **over: Any) -> dict[str, Any]:
    body = {"name": name, "category": "rashguard", "price": "950", "sizes": ["S", "M"]}
    r = admin.post("/api/v1/shop/items", json={**body, **over})
    assert r.status_code == 201, r.text
    return dict(r.json())


def _ask(c: TestClient, item_id: str, expect: int = 201, **body: Any) -> Any:
    r = c.post("/api/v1/my/shop/orders", json={"item_id": item_id, **body})
    assert r.status_code == expect, r.text
    return r.json()


def _family(app: FastAPI, admin: TestClient, db: Session) -> tuple[TestClient, str, str]:
    """A parent of two children; returns the parent's browser and the two athletes."""
    first = _athlete(admin, "Перший", _born(10))
    second = _athlete(admin, "Другий", _born(12))
    parent = _join(app, _invite(admin, first, "parent")["url"], "parent1")
    user = db.scalar(select(User).where(User.username == "parent1"))
    assert user is not None
    _link(admin, second, user_id=user.id, relation="parent")
    return parent, first, second


def test_catalogue_and_request_for_own_child(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    parent, first, second = _family(app, admin_client, db)
    item = _item(admin_client, description="Для тренувань")
    hidden = _item(admin_client, "Знятий", is_active=False)
    out = _item(admin_client, "Немає", availability="out", sizes=[])

    # The menu, the catalogue: active items only, with the cabinet's own photo address.
    assert 'href="/my/shop"' in parent.get("/my").text
    html = parent.get("/my/shop").text
    assert f'data-shop-item="{item["id"]}"' in html and hidden["id"] not in html
    names = [i["name"] for i in parent.get("/api/v1/my/shop/items").json()]
    assert set(names) == {"Рашгард", "Немає"}
    page = parent.get(f"/my/shop/items/{item['id']}").text
    assert "Для тренувань" in page and "data-my-order-form" in page
    assert parent.get(f"/my/shop/items/{hidden['id']}").status_code == 404
    assert parent.get(f"/api/v1/my/shop/items/{hidden['id']}").status_code == 404
    assert "data-my-order-form" not in parent.get(f"/my/shop/items/{out['id']}").text

    # A request for the second child: an ordinary new order, name and price copied.
    order = _ask(parent, item["id"], athlete_id=second, size="M", quantity=2, note="До змагань")
    assert order["status"] == "new" and order["price"] == "950.00"
    assert order["athlete_id"] == second and order["item_name"] == "Рашгард"
    row = db.get(ShopOrder, order["id"])
    me = db.scalar(select(User).where(User.username == "parent1"))
    assert row is not None and me is not None and row.created_by == me.id
    # The staff sees it with the others.
    staff = admin_client.get("/api/v1/shop/orders", params={"status": "new"}).json()
    assert [o["id"] for o in staff] == [order["id"]]
    assert admin_client.get("/shop/orders").text.count(order["id"]) >= 1
    # The account's own list.
    mine = parent.get("/api/v1/my/shop/orders").json()
    assert [o["id"] for o in mine] == [order["id"]]
    assert "До змагань" in parent.get("/my/shop/orders").text

    # Not for another family's athlete, an unknown size, a taken-off or sold-out item.
    stranger = _athlete(admin_client, "Чужий", _born(11))
    r = _ask(parent, item["id"], 422, athlete_id=stranger, size="S")
    assert r["errors"] == {"athlete_id": "shop.error.athlete"}
    assert _ask(parent, item["id"], 422, athlete_id=first, size="XXL")["errors"] == {
        "size": "shop.error.size"
    }
    assert _ask(parent, hidden["id"], 404, athlete_id=first)
    r = _ask(parent, out["id"], 422, athlete_id=first)
    assert r["errors"] == {"item_id": "shop.error.unavailable"}
    assert _ask(parent, item["id"], 422, athlete_id=first, size="S", quantity=6)


def test_the_web_form_and_cancelling(app: FastAPI, admin_client: TestClient) -> None:
    aid = _athlete(admin_client, "Самостійний", _born(20))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "selfie")
    item = _item(admin_client, sizes=[])
    token = page_csrf(c, f"/my/shop/items/{item['id']}")
    # With one athlete the choice is not shown: the own athlete is taken.
    assert 'name="athlete_id" value="' in c.get(f"/my/shop/items/{item['id']}").text
    r = c.post(
        f"/my/shop/items/{item['id']}/order",
        data={"csrf_token": token, "athlete_id": aid, "quantity": "1"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == "/my/shop/orders"
    order = c.get("/api/v1/my/shop/orders").json()[0]
    assert "data-cancel-order" in c.get("/my/shop/orders").text
    # The same item for the same athlete again while the first is new: refused.
    again = c.post(
        f"/my/shop/items/{item['id']}/order",
        data={"csrf_token": token, "athlete_id": aid, "quantity": "1"},
    )
    assert again.status_code == 422 and "Такий запит уже є" in again.text
    # Cancel, then the request may be made again.
    r = c.post(
        f"/my/shop/orders/{order['id']}/cancel", data={"csrf_token": token}, follow_redirects=False
    )
    assert r.status_code == 303
    assert c.get("/api/v1/my/shop/orders").json()[0]["status"] == "cancelled"
    second = _ask(c, item["id"])  # the only athlete is taken
    # Once the club has acted on it, the cabinet cannot cancel it.
    r = admin_client.patch(f"/api/v1/shop/orders/{second['id']}", json={"status": "ordered"})
    assert r.status_code == 200, r.text
    r = c.post(f"/api/v1/my/shop/orders/{second['id']}/cancel")
    assert r.status_code == 422 and r.json()["errors"] == {"status": "shop.cabinet.error.not_new"}
    # Nothing else of an order can be changed from the cabinet.
    assert c.patch(f"/api/v1/shop/orders/{second['id']}", json={"paid": True}).status_code == 403


def test_limits(app: FastAPI, admin_client: TestClient) -> None:
    aid = _athlete(admin_client, "Активний", _born(20))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "active")
    item = _item(admin_client, sizes=[str(n) for n in range(1, 12)])
    for n in range(1, 11):
        _ask(c, item["id"], size=str(n))
    r = _ask(c, item["id"], 422, size="11")
    assert r["errors"] == {"item_id": "shop.cabinet.error.too_many"}
    # A request the club handed over no longer counts.
    first = c.get("/api/v1/my/shop/orders").json()[-1]
    admin_client.patch(f"/api/v1/shop/orders/{first['id']}", json={"status": "issued"})
    _ask(c, item["id"], size="11")


def test_another_family_and_an_ended_link(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    parent, first, _second = _family(app, admin_client, db)
    other_aid = _athlete(admin_client, "Інший", _born(20))
    other = _join(app, _invite(admin_client, other_aid, "self")["url"], "other")
    item = _item(admin_client, sizes=[])
    order = _ask(parent, item["id"], athlete_id=first)
    # Another family sees neither the request nor can cancel it.
    assert other.get("/api/v1/my/shop/orders").json() == []
    assert other.post(f"/api/v1/my/shop/orders/{order['id']}/cancel").status_code == 404
    # The link to the first child ends: its requests leave the list, none can be made.
    link = next(x for x in _account(admin_client, first)["links"])
    r = admin_client.delete(f"/api/v1/athletes/{first}/account/links/{link['id']}")
    assert r.status_code == 204
    assert parent.get("/api/v1/my/shop/orders").json() == []
    assert parent.post(f"/api/v1/my/shop/orders/{order['id']}/cancel").status_code == 404
    r = _ask(parent, item["id"], 422, athlete_id=first)
    assert r["errors"] == {"athlete_id": "shop.error.athlete"}


def test_closed_for_the_staff_and_when_switched_off(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient
) -> None:
    aid = _athlete(admin_client, "Перевірка", _born(20))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "checker")
    item = _item(admin_client)
    # The staff has its own shop; the cabinet's pages are not for it.
    for staff in (admin_client, coach_client):
        assert staff.get("/my/shop").status_code == 404
        assert staff.get("/api/v1/my/shop/items").status_code == 404
    # The staff's shop stays closed to the cabinet (also the staff's photo address).
    assert c.get("/shop").status_code == 403
    assert c.get(f"/shop/items/{item['id']}/photo").status_code == 403
    assert c.post("/api/v1/shop/orders", json={"item_id": item["id"]}).status_code == 403

    # The shop off for the role: no entry, no pages; the staff keeps it.
    disable_module(admin_client, "shop", "athlete")
    assert 'href="/my/shop"' not in c.get("/my").text
    assert c.get("/my/shop").status_code == 404
    assert c.get("/api/v1/my/shop/items").status_code == 404
    assert admin_client.get("/shop").status_code == 200


def test_closed_when_the_cabinets_are_off(app: FastAPI, admin_client: TestClient) -> None:
    aid = _athlete(admin_client, "Закритий", _born(20))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "closed")
    assert c.get("/my/shop").status_code == 200
    disable_module(admin_client, "portal")
    assert c.get("/my/shop").status_code == 404
    assert c.get("/api/v1/my/shop/orders").status_code == 404
