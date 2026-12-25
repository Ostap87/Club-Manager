"""The shop in the personal cabinet, what the review asked for: the limits count what the
account can see, a cancel never overwrites the staff, a daily limit, who asked, whose
note it is, one rule for whom an order can be made, and the doors that stay closed."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit.service import bind_actor
from app.core.context import Actor, ClubContext
from app.core.db import get_db
from app.core.errors import ValidationFailed
from app.core.events.bus import bus
from app.core.models import AuditLog, Club, Role, User
from app.modules.athletes.models import Athlete
from app.modules.shop import cabinet
from app.modules.shop.events import OrderRequested
from app.modules.shop.models import ShopItem, ShopOrder
from tests.api.conftest_b import disable_module
from tests.api.test_portal import _account, _athlete, _born, _invite, _join
from tests.api.test_shop_cabinet import _ask, _family, _item
from tests.conftest import Seed, clock_was_ahead

ROOT = Path(__file__).resolve().parents[2]


def _user(db: Session, username: str) -> User:
    user = db.scalar(select(User).where(User.username == username))
    assert user is not None
    return user


def _order(db: Session, order_id: str) -> ShopOrder:
    db.expire_all()
    row = db.get(ShopOrder, order_id)
    assert row is not None
    return row


def _end_link(admin: TestClient, athlete_id: str) -> None:
    link = _account(admin, athlete_id)["links"][0]
    r = admin.delete(f"/api/v1/athletes/{athlete_id}/account/links/{link['id']}")
    assert r.status_code == 204


# ---- must fix 1: the cap counts what the account can see ---------------------------------


def test_cap_does_not_count_requests_the_account_no_longer_sees(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    parent, first, second = _family(app, admin_client, db)
    item = _item(admin_client, sizes=[str(n) for n in range(1, 13)])
    for n in range(1, 11):
        _ask(parent, item["id"], athlete_id=first, size=str(n))
    r = _ask(parent, item["id"], 422, athlete_id=second, size="11")
    assert r["errors"] == {"item_id": "shop.cabinet.error.too_many"}
    # The link to the first child ends: its ten requests are the club's to finish. The
    # account sees none of them and is not held back by them.
    _end_link(admin_client, first)
    assert parent.get("/api/v1/my/shop/orders").json() == []
    made = _ask(parent, item["id"], athlete_id=second, size="11")
    assert [o["id"] for o in parent.get("/api/v1/my/shop/orders").json()] == [made["id"]]
    # The staff still has all eleven.
    assert len(admin_client.get("/api/v1/shop/orders", params={"status": "new"}).json()) == 11


# ---- must fix 2: cancel is one conditional write -----------------------------------------


def test_cancel_never_overwrites_what_the_staff_did(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    aid = _athlete(admin_client, "Самостійний", _born(20))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "selfie")
    me = _user(db, "selfie")
    item = _item(admin_client, sizes=[])
    events: list[OrderRequested] = []
    bus.subscribe(OrderRequested, events.append)
    order = _ask(c, item["id"], note="Синій")
    assert [(e.order_id, e.actor_id, e.athlete_id) for e in events] == [(order["id"], me.id, aid)]

    # Two sessions: the cabinet has read the request as "new" ...
    session = get_db().session()
    try:
        actor = Actor(me.id, "selfie", seed.club.id, Role.ATHLETE)
        bind_actor(session, actor)
        shop = cabinet.CabinetShop(session, ClubContext(club_id=seed.club.id, actor=actor))
        read = shop.order(order["id"])
        assert read.status == "new"
        # ... the staff takes it up and marks it paid at that moment ...
        r = admin_client.patch(
            f"/api/v1/shop/orders/{order['id']}", json={"status": "ordered", "paid": True}
        )
        assert r.status_code == 200, r.text
        # ... and the cabinet's cancel, made from what it read, changes nothing.
        with pytest.raises(ValidationFailed) as refused:
            shop.cancel(read)
        assert refused.value.errors == {"status": "shop.cabinet.error.not_new"}
        session.commit()
        assert read.status == "ordered"  # the object says what the row says
    finally:
        session.close()
    row = _order(db, order["id"])
    assert (row.status, row.paid) == ("ordered", True)

    # The same through the page: an error, the order stays as the staff left it.
    r = c.post(f"/my/shop/orders/{order['id']}/cancel", follow_redirects=False)
    assert r.status_code == 303 and "error:shop.cabinet.error.not_new" in r.headers["set-cookie"]
    assert _order(db, order["id"]).status == "ordered"

    # A request that is still new is cancelled once; the second cancel is refused.
    second = _ask(c, item["id"])
    r = c.post(f"/my/shop/orders/{second['id']}/cancel", follow_redirects=False)
    assert (
        r.status_code == 303 and "success:shop.cabinet.flash.cancelled" in r.headers["set-cookie"]
    )
    row = _order(db, second["id"])
    assert (row.status, row.updated_by) == ("cancelled", me.id)
    r = c.post(f"/api/v1/my/shop/orders/{second['id']}/cancel")
    assert r.status_code == 422 and r.json()["errors"] == {"status": "shop.cabinet.error.not_new"}
    # The audit log has the request and the cancel, both by the account.
    log = db.scalars(
        select(AuditLog)
        .where(AuditLog.entity_type == "shop_order", AuditLog.entity_id == second["id"])
        .order_by(AuditLog.created_at)
    ).all()
    assert [(a.action, a.actor_id) for a in log] == [("create", me.id), ("update", me.id)]
    assert log[1].changes == {"status": ["new", "cancelled"]}
    assert len(events) == 2


# ---- should fix 3: a limit on filing and cancelling in a loop ---------------------------


def test_daily_limit_counts_cancelled_requests(
    app: FastAPI, admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert cabinet.DAILY_MAX > cabinet.OPEN_MAX  # the open limit is reached first
    # The messages name the limits the code has.
    text = json.loads((ROOT / "app/modules/shop/locale/uk.json").read_text("utf-8"))
    assert f"не більше {cabinet.DAILY_MAX} запитів" in text["shop.cabinet.error.daily"]
    assert f"уже {cabinet.OPEN_MAX} відкритих" in text["shop.cabinet.error.too_many"]
    assert f"від 1 до {cabinet.QUANTITY_MAX}" in text["shop.cabinet.error.quantity"]
    monkeypatch.setattr(cabinet, "DAILY_MAX", 3)
    aid = _athlete(admin_client, "Наполегливий", _born(20))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "looper")
    item = _item(admin_client, sizes=[])
    for _n in range(3):
        made = _ask(c, item["id"])
        assert c.post(f"/api/v1/my/shop/orders/{made['id']}/cancel").status_code == 200
    r = _ask(c, item["id"], 422)
    assert r["errors"] == {"item_id": "shop.cabinet.error.daily"}
    page = c.post(f"/my/shop/items/{item['id']}/order", data={"quantity": "1"})
    assert page.status_code == 422 and "За добу можна залишити не більше" in page.text
    assert len(admin_client.get("/api/v1/shop/orders").json()) == 3
    clock_was_ahead(monkeypatch, cabinet)
    _ask(c, item["id"])


# ---- should fix 4 and 5: who asked, and whose note it is --------------------------------


def test_staff_sees_who_asked_and_does_not_write_into_the_accounts_note(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session
) -> None:
    child = _athlete(admin_client, "Спільна", _born(10))
    mother = _join(app, _invite(admin_client, child, "parent")["url"], "mother", "Олена Мама")
    father = _join(app, _invite(admin_client, child, "parent")["url"], "father", "Петро Тато")
    item = _item(admin_client, sizes=["S"])
    # Two parents of one child may each ask for the same thing: the rule is per account.
    hers = _ask(mother, item["id"], size="S", note="Синій, будь ласка")
    his = _ask(father, item["id"], size="S")
    assert [o["id"] for o in mother.get("/api/v1/my/shop/orders").json()] == [hers["id"]]
    assert [o["id"] for o in father.get("/api/v1/my/shop/orders").json()] == [his["id"]]
    assert father.post(f"/api/v1/my/shop/orders/{hers['id']}/cancel").status_code == 404
    staff = admin_client.post(
        "/api/v1/shop/orders", json={"item_id": item["id"], "customer": "Гість", "size": "S"}
    ).json()

    # The staff can tell the two rows apart, and from the ones it recorded itself.
    rows = {o["id"]: o for o in admin_client.get("/api/v1/shop/orders").json()}
    assert rows[hers["id"]]["from_cabinet"] == "Олена Мама"
    assert rows[his["id"]]["from_cabinet"] == "Петро Тато"
    assert rows[staff["id"]]["from_cabinet"] is None
    page = admin_client.get("/shop/orders").text
    assert "З кабінету: Олена Мама" in page and "З кабінету: Петро Тато" in page
    assert page.count("data-from-cabinet") == 2

    # The note of a request from a cabinet is the account's own text, shown to it: the
    # staff cannot put a remark of its own there.
    url = f"/api/v1/shop/orders/{hers['id']}"
    r = admin_client.patch(url, json={"note": "Телефонувати після 18, боржниця"})
    assert r.status_code == 422 and r.json()["errors"] == {"note": "shop.error.note_from_cabinet"}
    assert admin_client.patch(url, json={"note": ""}).status_code == 422
    # Sending the note back unchanged with a new status is fine.
    r = admin_client.patch(url, json={"status": "ordered", "note": "Синій, будь ласка"})
    assert r.status_code == 200 and r.json()["note"] == "Синій, будь ласка"
    mine = mother.get("/api/v1/my/shop/orders").json()[0]
    assert (mine["status"], mine["note"]) == ("ordered", "Синій, будь ласка")
    assert "Синій, будь ласка" in mother.get("/my/shop/orders").text
    assert "боржниця" not in mother.get("/my/shop/orders").text
    # An order the staff recorded keeps a note the staff may change.
    r = admin_client.patch(f"/api/v1/shop/orders/{staff['id']}", json={"note": "Передзвонити"})
    assert r.status_code == 200 and r.json()["note"] == "Передзвонити"


# ---- should fix 6: one rule for whom an order can be made --------------------------------


def test_only_for_an_athlete_who_trains_now_as_on_the_staff_side(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    parent, first, second = _family(app, admin_client, db)
    item = _item(admin_client, sizes=[])
    row = db.get(Athlete, first)
    assert row is not None
    row.status = "left"
    db.commit()
    # The staff cannot order for an athlete who left; neither can the cabinet.
    r = admin_client.post("/api/v1/shop/orders", json={"item_id": item["id"], "athlete_id": first})
    assert r.status_code == 422 and r.json()["errors"] == {"athlete_id": "shop.error.athlete"}
    r = _ask(parent, item["id"], 422, athlete_id=first)
    assert r["errors"] == {"athlete_id": "shop.error.athlete"}
    # The form offers the child who trains (no choice left to make).
    page = parent.get(f"/my/shop/items/{item['id']}").text
    assert "data-my-order-form" in page and 'id="o-athlete"' not in page
    assert f'name="athlete_id" value="{second}"' in page
    assert _ask(parent, item["id"])["athlete_id"] == second
    # Nobody trains now: no form, and a line that says why.
    other = db.get(Athlete, second)
    assert other is not None
    other.status = "paused"
    db.commit()
    page = parent.get(f"/my/shop/items/{item['id']}").text
    assert "data-my-order-form" not in page and "data-not-training" in page
    assert _ask(parent, item["id"], 422)["errors"] == {"athlete_id": "shop.error.athlete"}
    # What was asked before stays in the list and can still be cancelled.
    (mine,) = parent.get("/api/v1/my/shop/orders").json()
    assert parent.post(f"/api/v1/my/shop/orders/{mine['id']}/cancel").status_code == 200


# ---- the doors that stay closed ---------------------------------------------------------


def test_turned_18_and_another_club(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    child = _athlete(admin_client, "Майже дорослий", _born(17))
    parent = _join(app, _invite(admin_client, child, "parent")["url"], "parent17")
    me = _user(db, "parent17")
    item = _item(admin_client, sizes=[])
    order = _ask(parent, item["id"])
    # The child turns 18: the parent's access ends by itself, in the shop too.
    row = db.get(Athlete, child)
    assert row is not None
    row.birth_date = _born(18)
    db.commit()
    assert parent.get("/api/v1/my/shop/orders").json() == []
    assert "data-my-order" not in parent.get("/my/shop/orders").text
    assert parent.post(f"/api/v1/my/shop/orders/{order['id']}/cancel").status_code == 404
    assert parent.post(f"/my/shop/orders/{order['id']}/cancel").status_code == 404
    r = _ask(parent, item["id"], 422, athlete_id=child)
    assert r["errors"] == {"athlete_id": "shop.error.athlete"}
    page = parent.post(f"/my/shop/items/{item['id']}/order", data={"athlete_id": child})
    assert page.status_code == 422
    assert _order(db, order["id"]).status == "new" and len(db.scalars(select(ShopOrder)).all()) == 1

    # Another club's item, photo and order are not there for this account, whatever ids
    # it sends.
    foreign = Club(name="Other Club", slug="other-club")
    db.add(foreign)
    db.flush()
    theirs = ShopItem(club_id=foreign.id, name="Foreign", photo_key=f"{foreign.id}/shop/x.jpg")
    db.add(theirs)
    db.flush()
    their_order = ShopOrder(
        club_id=foreign.id, item_id=theirs.id, item_name="Foreign", created_by=me.id
    )
    db.add(their_order)
    db.commit()
    assert parent.get(f"/my/shop/items/{theirs.id}").status_code == 404
    assert parent.get(f"/my/shop/items/{theirs.id}/photo").status_code == 404
    assert parent.get(f"/api/v1/my/shop/items/{theirs.id}").status_code == 404
    assert _ask(parent, theirs.id, 404)
    assert parent.post(f"/my/shop/items/{theirs.id}/order", data={}).status_code == 404
    assert parent.post(f"/api/v1/my/shop/orders/{their_order.id}/cancel").status_code == 404
    assert parent.post(f"/my/shop/orders/{their_order.id}/cancel").status_code == 404
    assert theirs.id not in parent.get("/my/shop").text
    assert _order(db, their_order.id).status == "new"


def test_web_form_and_api_take_only_what_is_theirs_to_say(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    parent, first, _second = _family(app, admin_client, db)
    stranger = _athlete(admin_client, "Чужий", _born(11))
    item = _item(admin_client, sizes=[])
    url = f"/my/shop/items/{item['id']}/order"

    def refused(**form: str) -> str:
        r = parent.post(url, data=form)
        assert r.status_code == 422, form
        return r.text

    # Another family's athlete; no athlete chosen when there are two.
    assert "Оберіть спортсмена зі списку" in refused(athlete_id=stranger, quantity="1")
    assert "Оберіть спортсмена зі списку" in refused(quantity="1")
    # The quantity: 1 to 5, a number.
    for bad in ("0", "6", "багато"):
        assert "Кількість — від 1 до 5" in refused(athlete_id=first, quantity=bad)
    assert db.scalars(select(ShopOrder)).all() == []
    # Fields that are not the account's to set are not looked at.
    extra = {"price": "1", "status": "issued", "paid": "1", "currency": "USD", "customer": "X"}
    r = parent.post(
        url, data={"athlete_id": first, "quantity": "2", **extra}, follow_redirects=False
    )
    assert r.status_code == 303
    row = db.scalars(select(ShopOrder)).one()
    assert (str(row.price), row.status, row.paid, row.currency) == ("950.00", "new", False, "UAH")
    assert (row.customer, row.quantity, row.athlete_id) == (None, 2, first)

    # The API refuses unknown fields outright, and a note that is too long.
    body = {"item_id": item["id"], "athlete_id": first}
    for field, value in (("price", 1), ("status", "issued"), ("paid", True)):
        r = parent.post("/api/v1/my/shop/orders", json={**body, field: value})
        assert r.status_code == 422, field
    r = parent.post("/api/v1/my/shop/orders", json={**body, "note": "x" * 501})
    assert r.status_code == 422 and r.json()["errors"] == {"note": "shop.error.note_long"}
    assert len(db.scalars(select(ShopOrder)).all()) == 1


def _posts(c: TestClient, item_id: str, order_id: str) -> list[int]:
    """Every writing route of the cabinet's shop."""
    return [
        c.post(f"/my/shop/items/{item_id}/order", data={"quantity": "1"}).status_code,
        c.post(f"/my/shop/orders/{order_id}/cancel").status_code,
        c.post("/api/v1/my/shop/orders", json={"item_id": item_id}).status_code,
        c.post(f"/api/v1/my/shop/orders/{order_id}/cancel").status_code,
    ]


def test_writing_routes_are_closed_for_the_staff_and_when_switched_off(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session
) -> None:
    aid = _athlete(admin_client, "Перевірка", _born(20))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "checker")
    item = _item(admin_client, sizes=[])
    order = _ask(c, item["id"])
    # The staff has no cabinet: not even an administrator writes through it.
    for staff in (admin_client, coach_client):
        assert _posts(staff, item["id"], order["id"]) == [404] * 4
    # The shop off for the role "athlete or parent".
    disable_module(admin_client, "shop", "athlete")
    assert _posts(c, item["id"], order["id"]) == [404] * 4
    assert _order(db, order["id"]).status == "new"
    assert len(db.scalars(select(ShopOrder)).all()) == 1
    r = admin_client.put(
        "/api/v1/admin/modules", json={"module": "shop", "role": "athlete", "enabled": True}
    )
    assert r.status_code == 204
    assert c.get("/my/shop").status_code == 200
    # The cabinets themselves off.
    disable_module(admin_client, "portal")
    assert _posts(c, item["id"], order["id"]) == [404] * 4
    assert _order(db, order["id"]).status == "new"
    assert len(db.scalars(select(ShopOrder)).all()) == 1


def test_cabinet_photo_route(app: FastAPI, admin_client: TestClient) -> None:
    aid = _athlete(admin_client, "Глядач", _born(20))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "viewer")
    item = _item(admin_client)
    bare = _item(admin_client, "Без фото")
    buf = io.BytesIO()
    Image.new("RGB", (900, 600), (20, 120, 200)).save(buf, "PNG")
    r = admin_client.put(
        f"/api/v1/shop/items/{item['id']}/photo", files={"file": ("p.png", buf.getvalue())}
    )
    assert r.status_code == 200, r.text
    shown: dict[str, Any] = c.get(f"/api/v1/my/shop/items/{item['id']}").json()
    assert shown["photo_url"].startswith(f"/my/shop/items/{item['id']}/photo?v=")
    assert shown["thumb_url"].endswith("&size=thumb")
    full = c.get(shown["photo_url"])
    thumb = c.get(shown["thumb_url"])
    assert full.status_code == thumb.status_code == 200
    assert full.headers["content-type"] == thumb.headers["content-type"] == "image/jpeg"
    assert full.headers["cache-control"] == "private, max-age=86400"
    assert full.headers["x-content-type-options"] == "nosniff"
    with Image.open(io.BytesIO(full.content)) as big, Image.open(io.BytesIO(thumb.content)) as sm:
        assert big.size == (600, 600) and sm.size == (200, 200)
    assert shown["photo_url"].split("?")[0] in c.get("/my/shop").text
    # No photo, an item taken off the catalogue, an id that is not an item.
    assert c.get(f"/my/shop/items/{bare['id']}/photo").status_code == 404
    off = admin_client.patch(f"/api/v1/shop/items/{item['id']}", json={"is_active": False})
    assert off.status_code == 200
    assert c.get(f"/my/shop/items/{item['id']}/photo").status_code == 404
    assert c.get("/my/shop/items/nothing/photo").status_code == 404


# ---- a paid request is not cancelled from a cabinet ------------------------------------


def _pay(admin: TestClient, order_id: str) -> None:
    r = admin.patch(f"/api/v1/shop/orders/{order_id}", json={"paid": True})
    assert r.status_code == 200, r.text


def test_a_paid_request_is_not_cancelled_by_the_family(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    aid = _athlete(admin_client, "Самостійний", _born(20))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "payer")
    items = [_item(admin_client, f"Річ {n}", sizes=[]) for n in range(3)]
    body = {"lines": [{"item_id": i["id"]} for i in items]}
    r = c.post("/api/v1/my/shop/orders/together", json=body)
    assert r.status_code == 201, r.text
    paid, *rest = (o["id"] for o in r.json())
    assert c.get("/my/shop/orders").text.count("data-cancel-order") == 3
    _pay(admin_client, paid)
    html = c.get("/my/shop/orders").text
    assert html.count("data-cancel-order") == 2
    assert f'action="/my/shop/orders/{paid}/cancel"' not in html
    # From a page opened before.
    r = c.post(f"/my/shop/orders/{paid}/cancel", follow_redirects=False)
    assert "error:shop.cabinet.error.no_cancel" in r.headers["set-cookie"]
    r = c.post(f"/api/v1/my/shop/orders/{paid}/cancel")
    assert r.status_code == 422 and r.json()["errors"] == {"status": "shop.cabinet.error.no_cancel"}
    row = _order(db, paid)
    assert (row.status, row.paid) == ("new", True)
    # "All that is new" leaves the paid one; alone it is refused.
    c.post(f"/my/shop/orders/{paid}/cancel", data={"together": "1"}, follow_redirects=False)
    assert [_order(db, i).status for i in (paid, *rest)] == ["new", "cancelled", "cancelled"]
    r = c.post(f"/my/shop/orders/{paid}/cancel", data={"together": "1"}, follow_redirects=False)
    assert "error:shop.cabinet.error.no_cancel" in r.headers["set-cookie"]


def test_a_minor_whose_parents_pay_is_not_told_that_it_is_paid(
    app: FastAPI, admin_client: TestClient
) -> None:
    aid = _athlete(admin_client, "Підліток", _born(15))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "teenager")
    _join(app, _invite(admin_client, aid, "parent")["url"], "mother", "Мама")
    order = _ask(c, _item(admin_client, sizes=[])["id"])["id"]
    before = c.get("/my/shop/orders").text
    _pay(admin_client, order)
    # The page is the same as of an unpaid one, the button too.
    assert "data-cancel-order" in before
    assert "data-cancel-order" in c.get("/my/shop/orders").text
    html = c.post(f"/my/shop/orders/{order}/cancel").text
    assert "вже не можна скасувати тут" in html and "плач" not in html.split("<main", 1)[1].lower()
