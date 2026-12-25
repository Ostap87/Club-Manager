"""The search, the filters and the pages of the lists of things: equipment, the shop, the
payments of a month, what another club shared, the contacts."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.rbac.permissions import Role
from app.modules.equipment.models import EquipmentIssue
from app.modules.shop.models import ShopOrder
from tests.api.conftest_b import athlete, club, set_level
from tests.api.test_equipment import _day, _give, _overdue, _return, _thing
from tests.api.test_helpers import _helper
from tests.api.test_membership import _membership, _plan
from tests.api.test_membership_summary import THIS, _pay
from tests.api.test_sharing import _level, _share
from tests.api.test_shop import _item, _order
from tests.api.test_shop_cabinet import _family
from tests.conftest import Seed, add_user, club_day, page_csrf, web_login

TODAY = club_day()


def _page(client: TestClient, base: str, **params: Any) -> str:
    r = client.get(f"{base}?{urlencode(params)}")
    assert r.status_code == 200, r.text
    return r.text


# ---- equipment -----------------------------------------------------------------------------


def _issued(client: TestClient, **params: Any) -> list[str]:
    html = _page(client, "/equipment/issues", **params)
    return re.findall(r'data-equipment-issue="(\w+)"', html)


def test_issues_by_athlete_item_kind_and_day(admin_client: TestClient) -> None:
    anna = athlete(admin_client, "Дем'янчук", None, first="Ганна")
    ihor = athlete(admin_client, "Ґудзь", None, first="Ігор")
    kimono = _give(admin_client, _thing(admin_client, "Кімоно біле", kind="kimono"), anna)
    gloves = _give(
        admin_client,
        _thing(admin_client, "Рукавиці", kind="gloves", inventory_number="Р-7"),
        anna,
        due_on=_day(30),
    )
    late = _overdue(admin_client, _thing(admin_client, "Кімоно синє", kind="kimono"), ihor)
    back = _give(admin_client, _thing(admin_client, "Шолом", kind="helmet"), ihor)
    _return(admin_client, back)

    assert _issued(admin_client) == [late, kimono, gloves]  # what is not returned
    assert _issued(admin_client, q="демянч") == [kimono, gloves]
    assert _issued(admin_client, q="гудзь") == [late]
    assert _issued(admin_client, q="Демʼянчук кімон") == [kimono]  # the person and the thing
    assert _issued(admin_client, q="№р-7") == [gloves]
    assert _issued(admin_client, q="гудзь", status="all") == [late, back]
    assert _issued(admin_client, kind="kimono") == [late, kimono]
    assert _issued(admin_client, kind="kimono", status="overdue") == [late]
    due = {"due.min": _day(20), "due.max": _day(40)}
    assert _issued(admin_client, **due) == [gloves]
    assert _issued(admin_client, q="'") == []

    page = _page(admin_client, "/equipment/issues", q="демянч", status="open")
    # The tabs keep the search, «Скинути все» keeps the tab.
    assert "status=returned&amp;q=" in page and "Знайдено: 2" in page
    empty = _page(admin_client, "/equipment/issues", q="нікого", status="all")
    assert "data-empty-reset" in empty and 'href="/equipment/issues?status=all"' in empty


def test_old_issues_are_reached_page_by_page(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    who = athlete(admin_client, "Давній", None)
    item = _thing(admin_client, "Лапи")
    first = TODAY - timedelta(days=400)
    db.add_all(
        EquipmentIssue(
            club_id=seed.club.id,
            item_id=item,
            athlete_id=who,
            issued_on=first + timedelta(days=n),
            due_on=first + timedelta(days=n + 1),
            returned_on=first + timedelta(days=n + 1),
            returned_condition="good",
        )
        for n in range(305)
    )
    db.commit()
    page = _page(admin_client, "/equipment/issues", status="returned", q="давній")
    assert page.count("data-equipment-issue=") == 20 and "Знайдено: 305" in page
    assert "q=%D0%B4" in page[page.index("data-pager") :]
    last = _page(admin_client, "/equipment/issues", status="returned", q="давній", page=16)
    assert last.count("data-equipment-issue=") == 5
    assert f"Видано {first.strftime('%d.%m.%Y')}" in last


def test_a_coach_finds_only_own_athletes_in_the_equipment(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home, away = club(admin_client, "Дім", [seed.coach.id]), club(admin_client, "Чужий")
    ours = athlete(admin_client, "Свояченко", home)
    theirs = athlete(admin_client, "Чужинський", away)
    own = _give(admin_client, _thing(admin_client, "Кімоно", kind="kimono"), ours)
    other = _give(admin_client, _thing(admin_client, "Шолом", kind="helmet"), theirs)
    set_level(admin_client, seed, "equipment.item", "read")
    names = "Назва, номер або в кого річ"
    # Without the right to the issues the list of things does not find by a holder.
    page = _page(coach_client, "/equipment", q="свояч")
    assert "data-equipment-item=" not in page and names not in page
    set_level(admin_client, seed, "equipment.issue", "read")
    page = _page(coach_client, "/equipment", q="свояч")
    assert page.count("data-equipment-item=") == 1 and names in page
    assert "data-equipment-item=" not in _page(coach_client, "/equipment", q="чужин")

    assert _issued(coach_client, status="all") == [own]
    for query in ({"q": "чужин"}, {"q": "шолом"}, {"kind": "helmet"}):
        assert _issued(coach_client, status="all", **query) == [], query
    # A club of others is not among the coach's choices: such a value does nothing.
    assert _issued(coach_client, status="all", club=away) == [own]
    # The kinds offered are those of the issues on the page.
    assert 'value="helmet"' not in _page(coach_client, "/equipment/issues")
    assert _issued(admin_client, club=away) == [other]
    # The club is a filter for those who may read the athletes; a phone, their contacts.
    set_level(admin_client, seed, "athlete.core", "none")
    assert _issued(coach_client, status="all", club=away) == [own]
    r = admin_client.patch(f"/api/v1/athletes/{ours}", json={"phone": "+380671112233"})
    assert r.status_code == 200, r.text
    assert _issued(admin_client, q="067 111") == [own]
    set_level(admin_client, seed, "athlete.contacts", "none")
    assert _issued(coach_client, q="067 111") == []


def test_things_by_kind_and_state_in_pages(admin_client: TestClient) -> None:
    for n in range(23):
        _thing(admin_client, f"Рукавиці {n:02}", kind="gloves")
    held = _thing(admin_client, "Кімоно", kind="kimono", inventory_number="К-1")
    _give(admin_client, held, athlete(admin_client, "Мар'яненко", None))
    page = _page(admin_client, "/equipment", kind="gloves", status="free")
    assert page.count("data-equipment-item=") == 20 and "Знайдено: 23" in page
    second = _page(admin_client, "/equipment", kind="gloves", status="free", page=2)
    assert second.count("data-equipment-item=") == 3
    for query in ({"q": "маряненко"}, {"q": "№ к-1"}, {"status": "issued"}):
        page = _page(admin_client, "/equipment", **query)
        assert page.count("data-equipment-item=") == 1 and held in page, query
    assert "data-empty-reset" in _page(admin_client, "/equipment", kind="helmet")
    # A value nobody knows neither filters nor breaks the page.
    assert "Знайдено: 24" in _page(admin_client, "/equipment", kind="tank", status="eaten")


# ---- the shop ------------------------------------------------------------------------------


def _items(html: str) -> list[str]:
    return re.findall(r'data-shop-item="(\w+)"', html)


def test_the_catalogue_is_searched(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    white = _item(
        admin_client, "Кімоно біле", category="kimono", code="KIM-A", availability="in_stock"
    )
    belt = _item(admin_client, "Пояс", category="belt", availability="out")
    gone = _item(admin_client, "Кімоно старе", category="kimono", is_active=False)
    parent, _first, _second = _family(app, admin_client, db)
    set_level(admin_client, seed, "shop.item", "read")
    for client, base in ((coach_client, "/shop"), (parent, "/my/shop")):
        for query, expected in (
            ({"q": "КІМОНО"}, [white["id"]]),
            ({"q": "kim-a"}, [white["id"]]),
            ({"availability": "out"}, [belt["id"]]),
            ({"category": "kimono", "availability": "in_stock"}, [white["id"]]),
            ({"category": "kimono", "show": "all"}, [white["id"]]),  # not for these two
            ({"q": "старе"}, []),
        ):
            assert _items(_page(client, base, **query)) == expected, (base, query)
        assert "data-empty-reset" in _page(client, base, q="старе")
        assert 'name="show"' not in _page(client, base)
    assert _items(_page(admin_client, "/shop", q="старе", show="all")) == [gone["id"]]
    for n in range(21):
        _item(admin_client, f"Футболка {n:02}", category="merch")
    for base, client in (("/shop", admin_client), ("/my/shop", parent)):
        page = _page(client, base, category="merch", q="футбол")
        assert len(_items(page)) == 20
        assert "category=merch" in page[page.index("data-pager") :]
        assert len(_items(_page(client, base, category="merch", q="футбол", page=2))) == 1


def _ordered(client: TestClient, **params: Any) -> list[str]:
    return re.findall(r'data-shop-order="(\w+)"', _page(client, "/shop/orders", **params))


def test_orders_by_who_what_payment_and_day(admin_client: TestClient, db: Session) -> None:
    who = athlete(admin_client, "Дем'янчук", None)
    kimono, cap = _item(admin_client, "Кімоно", sizes=[]), _item(admin_client, "Капа", sizes=[])
    a = _order(admin_client, kimono["id"], athlete_id=who)["id"]
    b = _order(admin_client, cap["id"], athlete_id=who)["id"]
    c = _order(admin_client, cap["id"], customer="Пані Єва")["id"]
    admin_client.patch(f"/api/v1/shop/orders/{b}", json={"paid": True, "status": "issued"})
    # Late in the evening by UTC it is the next day in the club.
    late = datetime(2026, 3, 10, 22, 30, tzinfo=UTC)
    db.execute(update(ShopOrder).where(ShopOrder.id == c).values(created_at=late))
    db.commit()

    assert set(_ordered(admin_client, status="all", q="демянчук")) == {a, b}
    assert _ordered(admin_client, status="all", q="капа демянчук") == [b]
    assert _ordered(admin_client, q="єва") == [c]
    assert _ordered(admin_client, status="all", paid="yes") == [b]
    assert set(_ordered(admin_client, status="all", paid="no")) == {a, c}
    day = {"ordered.min": "2026-03-11", "ordered.max": "2026-03-11"}
    assert _ordered(admin_client, status="all", **day) == [c]
    before = {"ordered.max": "2026-03-10"}
    assert _ordered(admin_client, status="all", **before) == []

    # The counts of the tabs are of what is searched; a saved order comes back to it.
    page = _page(admin_client, "/shop/orders", status="open", q="демянчук", page=1)
    counts = dict(re.findall(r'status=(\w+)&amp;q=[^"]*"[^>]*>[^<]*<span[^>]*>(\d+)<', page))
    assert (counts["open"], counts["issued"], counts["all"]) == ("1", "1", "2")
    query = re.search(r'name="query" value="([^"]+)"', page)
    assert query is not None
    data = {
        "csrf_token": page_csrf(admin_client, "/shop/orders"),
        "query": query[1].replace("&amp;", "&"),
        "status": "ready",
        "page": "2",
    }
    r = admin_client.post(f"/shop/orders/{a}", data=data, follow_redirects=False)
    assert r.headers["location"].startswith("/shop/orders?status=open&q=%D0%B4")
    assert r.headers["location"].endswith("&page=2")
    empty = _page(admin_client, "/shop/orders", q="нікого", status="all")
    assert "data-empty-reset" in empty and "Замовлень ще немає" not in empty


def test_old_orders_are_reached(admin_client: TestClient, db: Session, seed: Seed) -> None:
    start = datetime(2026, 1, 1, 9, tzinfo=UTC)
    db.add_all(
        ShopOrder(
            club_id=seed.club.id,
            item_name=f"Капа {n}",
            customer="Гість",
            created_at=start + timedelta(minutes=n),
        )
        for n in range(310)
    )
    db.commit()
    last = _page(admin_client, "/shop/orders", page=16)
    assert last.count("data-shop-order=") == 10 and ">Капа 0<" in last
    assert _page(admin_client, "/shop/orders", q="капа 309").count("data-shop-order=") == 1


def test_a_coach_finds_only_the_orders_they_see(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home, away = club(admin_client, "Дім", [seed.coach.id]), club(admin_client, "Чужий")
    ours, theirs = athlete(admin_client, "Свій", home), athlete(admin_client, "Інакший", away)
    item = _item(admin_client, "Капа", sizes=[])["id"]
    own = _order(admin_client, item, athlete_id=ours)["id"]
    _order(admin_client, item, athlete_id=theirs)
    _order(admin_client, item, customer="Гість")
    set_level(admin_client, seed, "shop.item", "read")
    set_level(admin_client, seed, "shop.order", "write")
    assert _ordered(coach_client, q="капа") == [own]
    assert _ordered(coach_client, q="інакш") == _ordered(coach_client, q="гість") == []
    # An athlete who left the coach's clubs is not named, so is not found by the name.
    recorded = _order(coach_client, item, athlete_id=ours)["id"]
    r = admin_client.patch(f"/api/v1/athletes/{ours}", json={"member_club": away})
    assert r.status_code == 200, r.text
    assert _ordered(coach_client) == [recorded]
    assert _ordered(coach_client, q="свій") == []


# ---- the payments of a month ---------------------------------------------------------------


def _tables(html: str) -> tuple[str, str]:
    """The debtors and the payments."""
    debtors, _, payments = html[html.index('id="results"') :].partition('id="payments-h"')
    return debtors, payments


def test_the_search_of_a_month_leaves_its_sums(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home, away = club(admin_client, "Дім", [seed.coach.id]), club(admin_client, "Чужий")
    month = _plan(admin_client, "Місячний", "1200")
    for last, where, method in (("Дем'янчук", home, "card"), ("Ґудзь", away, "cash")):
        m = _membership(
            admin_client, athlete(admin_client, last, where), month, start_date=THIS.isoformat()
        )
        _pay(admin_client, m["id"], "500", THIS, method)
    whole = _page(admin_client, "/membership/summary")
    assert "data-summary-note" not in whole
    found = _page(admin_client, "/membership/summary", q="демянч")
    for table in _tables(found):
        assert "Дем&#39;янчук" in table and "Ґудзь" not in table
    # The sums stay, and the page says so.
    assert "data-summary-note" in found and "за весь місяць" in found
    sums = r"data-summary-received>.*?</div>.*?data-summary-debt>.*?</div>"
    was, now = (re.search(sums, x, re.S) for x in (whole, found))
    assert was is not None and now is not None and was[0] == now[0]
    debtors, payments = _tables(_page(admin_client, "/membership/summary", q="готівка"))
    assert "Ґудзь" in payments and "Дем&#39;янчук" not in payments
    assert "За цим пошуком нічого немає" in debtors and "Боргів немає" not in debtors

    set_level(admin_client, seed, "membership", "read")
    set_level(admin_client, seed, "membership.payment", "read")
    page = _page(coach_client, "/membership/summary", q="гудзь")
    assert "Ґудзь" not in page[page.index("data-summary-note") :]


def test_a_payer_in_the_bin_is_not_found_by_a_name_that_is_not_told(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    who = athlete(admin_client, "Прихований", home)
    plan = _plan(admin_client, "Місячний", "500")
    m = _membership(admin_client, who, plan, start_date=THIS.isoformat())
    _pay(admin_client, m["id"], "500", THIS)
    set_level(admin_client, seed, "membership", "read")
    set_level(admin_client, seed, "membership.payment", "read")
    assert admin_client.delete(f"/api/v1/athletes/{who}").status_code in (200, 204)
    row = "data-payment-trash"
    assert row in _page(admin_client, "/membership/summary", q="прихов")
    assert row not in _page(coach_client, "/membership/summary", q="прихов")


# ---- what another club shared --------------------------------------------------------------


@pytest.fixture
def receiver(app: FastAPI, db: Session, seed: Seed) -> Iterator[tuple[TestClient, str]]:
    user = add_user(db, seed.club, "coach2", "coach-two-password-123", Role.COACH)
    with TestClient(app) as c:
        web_login(c, "coach2", "coach-two-password-123")
        yield c, user.id


def test_only_shared_fields_are_searched(
    admin_client: TestClient, receiver: tuple[TestClient, str], seed: Seed
) -> None:
    client, user_id = receiver
    north, south = club(admin_client, "Північ"), club(admin_client, "Південь", [user_id])
    _level(admin_client, user_id, "athlete.core", "read")
    _level(admin_client, user_id, "athlete.share", "read")
    who = athlete(admin_client, "Дем'янчук", north)
    for n in range(21):
        athlete(admin_client, f"Відкритий{n:02}", north)
    phone = {"phone": "+380671112233"}
    assert admin_client.patch(f"/api/v1/athletes/{who}", json=phone).status_code == 200
    _status, sid = _share(admin_client, from_club=north, targets=[south], all_athletes="true")
    url = f"/sharing/{sid}"
    page = _page(client, url)
    assert "Знайдено: 22" in page and "data-pager-next" in page
    assert "Знайдено: 1<" in _page(client, url, q="демянчук")
    assert "Знайдено: 22" in _page(client, url, q="05.05.1995")
    hidden = _page(client, url, q="067111")
    assert "Знайдено: 0" in hidden and "data-empty-reset" in hidden


# ---- the contacts --------------------------------------------------------------------------


def test_contacts_by_phone_and_area(admin_client: TestClient) -> None:
    _helper(admin_client)
    _helper(admin_client, first_name="Мар'ян", last_name="Ґудзь", phone=None, areas=["media"])
    for query, count in (
        ({"q": "067 123"}, 1),
        ({"q": "+380 (67) 123-45-67"}, 1),
        ({"q": "гудзь марян"}, 1),
        ({"q": "067 999"}, 0),
        ({"area": "media"}, 2),
        ({"area": "transport"}, 1),
        ({"archived": "1"}, 0),
    ):
        assert f"Знайдено: {count}<" in _page(admin_client, "/helpers", **query), query
