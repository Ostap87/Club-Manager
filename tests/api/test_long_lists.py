"""The long lists of the staff in pages: what needs an action first, the filters kept in
the links, the day a link of the schedule opens, everybody of the list in an export."""

from __future__ import annotations

import re
from datetime import date, timedelta

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.modules.athletes.models import Athlete
from app.modules.competitions.models import Result
from app.modules.shop.models import ShopItem
from tests.api.conftest_b import athlete, club, set_level
from tests.api.test_grading import _award
from tests.api.test_groups import LAST_WEEK, MONDAY, _group, _slot
from tests.api.test_insurance import _policy
from tests.api.test_membership_sessions import _membership, _plan
from tests.api.test_regalia import _rank
from tests.api.test_shop import _item, _order
from tests.conftest import Seed, club_day, page_csrf

TODAY = club_day()
FAR = (TODAY + timedelta(days=200)).isoformat()


def _names(html: str) -> list[str]:
    """The names of the rows, in the order of the page."""
    rows = re.findall(r'<td class="row-head".*?</td>', html, re.S)
    return [m.group(1) for r in rows if (m := re.search(r"(Р\d\d|[А-Я]\w+) Тест", r))]


def test_memberships_that_need_an_action_come_first(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    plan = _plan(admin_client, None, "Місяць")
    paid = {"price": "0", "end_date": FAR}
    for name, extra in (
        ("Спокійний", paid),
        ("Боржник", {"price": "900", "end_date": FAR}),
        ("Прострочений", {"price": "0", "end_date": (TODAY - timedelta(days=1)).isoformat()}),
    ):
        _membership(admin_client, athlete(admin_client, name, home), plan, **extra)
    order = _names(admin_client.get("/membership?tab=all").text)
    assert set(order[:2]) == {"Прострочений", "Боржник"} and order[2] == "Спокійний"

    # Without the right to see payments the place in the list does not tell about a debt.
    set_level(admin_client, seed, "membership", "read")
    set_level(admin_client, seed, "membership.payment", "none")
    page = coach_client.get("/membership?tab=all").text
    seen = _names(page)
    assert "data-debt-phone" not in page and "Борг" not in page
    assert seen[0] == "Прострочений" and len(seen) == 3
    by_name = _names(coach_client.get("/membership?tab=active").text)
    assert by_name == seen[1:]


def test_pages_of_memberships_keep_the_filter(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    plan = _plan(admin_client, None, "Місяць")
    for n in range(23):
        _membership(admin_client, athlete(admin_client, f"Р{n:02}", home), plan, price="0")
    url = f"/membership?tab=all&club={home}"
    first = admin_client.get(url).text
    assert len(_names(first)) == 20 and "Показати всі (23)" in first
    link = re.search(r'href="([^"]+)" rel="next"', first)
    assert link and "tab=all" in link[1] and f"club={home}" in link[1]
    second = admin_client.get(link[1].replace("&amp;", "&")).text
    assert len(_names(second)) == 3 and not set(_names(first)) & set(_names(second))
    assert len(_names(admin_client.get(url + "&page=all").text)) == 23
    # The API gives the whole list, as before.
    assert len(admin_client.get("/api/v1/membership").json()) == 23


def test_insurance_that_needs_an_action_comes_first(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    for name, days in (("Аякс", 200), ("Бук", None), ("Вовк", 10), ("Гай", -5)):
        a = athlete(admin_client, name, home)
        if days is not None:
            _policy(
                admin_client,
                a,
                valid_from=(TODAY - timedelta(days=90)).isoformat(),
                valid_until=(TODAY + timedelta(days=days)).isoformat(),
            )
    assert _names(admin_client.get("/insurance").text) == ["Гай", "Вовк", "Бук", "Аякс"]


def test_an_order_returns_to_its_page(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    item = _item(admin_client, "Капа", category="protection", sizes=[])
    order = _order(admin_client, item["id"], athlete_id=athlete(admin_client, "Покупець", home))
    data = {"csrf_token": page_csrf(admin_client, "/shop/orders"), "status": "ready", "tab": "all"}
    for sent, expected in (("2", "&page=2"), ("all", "&page=all"), ("//evil.example", "")):
        r = admin_client.post(
            f"/shop/orders/{order['id']}", data={**data, "page": sent}, follow_redirects=False
        )
        assert r.status_code == 303
        assert r.headers["location"] == f"/shop/orders?status=all{expected}"


def _open_days(html: str) -> list[str]:
    days = re.split(r'(?=<li id="day-)', html)[1:]
    return [d[len('<li id="day-') :][:10] for d in days if 'class="row-toggle" open' in d]


def test_a_link_to_a_training_opens_its_day(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    group = _group(admin_client, home)
    for weekday in (2, 4):
        _slot(admin_client, group["id"], weekday, started_on=LAST_WEEK)
    assert _open_days(admin_client.get("/schedule").text) == [TODAY.isoformat()]
    # Another week: the first day with a training; a certain day: that one, with its week.
    following = MONDAY + timedelta(days=7)
    page = admin_client.get(f"/schedule?week={following}").text
    assert _open_days(page) == [(following + timedelta(days=1)).isoformat()]
    thursday = (following + timedelta(days=3)).isoformat()
    assert _open_days(admin_client.get(f"/schedule?day={thursday}").text) == [thursday]
    for strange in ("x", "9999-12-31", "0001-01-01"):
        assert admin_client.get(f"/schedule?day={strange}").status_code == 200


def test_everybody_of_the_list_is_only_who_the_person_sees(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    mine = club(admin_client, "Моя", [seed.coach.id])
    athlete(admin_client, "Свій", mine)
    athlete(admin_client, "Чужий", club(admin_client, "Чужа"))
    set_level(admin_client, seed, "exchange", "write")
    set_level(admin_client, seed, "athlete.core", "read")

    def exported(client: TestClient) -> str:
        data = {
            "csrf_token": page_csrf(client, "/exchange/export"),
            "everyone": "1",
            "columns": ["full_name"],
            "action": "export",
        }
        r = client.post("/exchange/export", data=data)
        assert r.status_code == 200 and r.content[:2] == b"PK", r.text
        preview = admin_client.post(
            "/api/v1/exchange/import/preview", files={"file": ("a.gce", r.content)}
        )
        assert preview.status_code == 200, preview.text
        return " ".join(sorted(row["name"] for row in preview.json()["rows"]))

    assert exported(coach_client) == "Свій Тест"
    assert exported(admin_client) == "Свій Тест Чужий Тест"
    # Nobody is chosen until the person says so.
    r = admin_client.post(
        "/exchange/export",
        data={
            "csrf_token": page_csrf(admin_client, "/exchange/export"),
            "columns": ["full_name"],
            "action": "export",
        },
    )
    assert r.status_code == 422


# ---- the review of the long lists ----------------------------------------------------------


def _exported(admin: TestClient, client: TestClient, **data: object) -> list[str]:
    """The names in the package that ``client`` downloads from the page."""
    body = {"csrf_token": page_csrf(client, "/exchange/export"), "columns": ["full_name"]}
    r = client.post("/exchange/export", data={**body, "action": "export", **data})
    assert r.status_code == 200 and r.content[:2] == b"PK", r.text
    preview = admin.post("/api/v1/exchange/import/preview", files={"file": ("a.gce", r.content)})
    assert preview.status_code == 200, preview.text
    return sorted(row["name"] for row in preview.json()["rows"])


def test_a_person_added_meanwhile_does_not_go_with_everybody(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    seen = athlete(admin_client, "Бачений", home)
    athlete(admin_client, "Новий", home)  # after the page with the list was opened
    sent = {"everyone": "1", "athletes": [seen]}
    assert _exported(admin_client, admin_client, **sent) == ["Бачений Тест"]
    # A refused form does not say "everybody" while somebody is left out.
    body = {"csrf_token": page_csrf(admin_client, "/exchange/export"), "action": "export"}
    r = admin_client.post("/exchange/export", data={**body, **sent})
    assert r.status_code == 422
    box = re.search(r'<input[^>]*name="everyone"[^>]*>', r.text)
    assert box and " checked" not in box[0]


def test_a_refused_set_of_fields_is_open_with_the_reason_beside_it(
    admin_client: TestClient,
) -> None:
    data = {
        "csrf_token": page_csrf(admin_client, "/exchange/export"),
        "columns": ["full_name"],
        "action": "save_preset",
        "preset_name": "",
    }
    r = admin_client.post("/exchange/export", data=data)
    assert r.status_code == 422
    fold = re.search(r'<details id="x-columns"[^>]*>', r.text)
    assert fold and " open" in fold[0]
    field = r.text[r.text.index('id="x-preset-name"') :]
    assert 'aria-describedby="preset_name-error"' in field[:300]
    assert field.index('id="preset_name-error"') < field.index('value="save_preset"')


def _twins(db: Session, seed: Seed, member_club: str) -> list[str]:
    """Two people alike in everything a list is ordered by, the greater id stored first."""
    ids = ["01ZZZZZZZZZZZZZZZZZZZZZZZZ", "01AAAAAAAAAAAAAAAAAAAAAAAA"]
    for one in ids:
        db.add(
            Athlete(
                id=one,
                club_id=seed.club.id,
                member_club_id=member_club,
                last_name="Близнюк",
                first_name="Тест",
                birth_date=date(1995, 5, 5),
                sort_name="близнюк тест",
                status="active",
            )
        )
        db.commit()
    return sorted(ids)


def test_equal_rows_keep_one_order_from_page_to_page(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім")
    ids = _twins(db, seed, home)

    def order(url: str, pattern: str) -> list[str]:
        found = re.findall(pattern, admin_client.get(url).text)
        return list(dict.fromkeys(found))

    plan = _plan(admin_client, None, "Місяць")
    links = {a: _membership(admin_client, a, plan)["id"] for a in reversed(ids)}
    listed = order("/membership?tab=all", r'href="/athletes/(\w{26})"')
    assert listed == ids and len(links) == 2
    assert order("/insurance", r'href="/athletes/(\w{26})#insurance"') == ids
    assert order("/athletes", r'href="/athletes/(\w{26})"') == ids

    for a in reversed(ids):
        _award(admin_client, a, _rank(admin_client, "bjj", "white"), 0, TODAY - timedelta(days=9))
    assert order("/grading?show=all", r'href="/athletes/(\w{26})\?tab=sport#regalia"') == ids

    for i, one in enumerate(reversed(ids)):
        db.add(ShopItem(id=one, club_id=seed.club.id, name="Капа", category="protection"))
        db.add(
            Result(
                id=one,
                club_id=seed.club.id,
                athlete_id=ids[i],
                event_name="Cup",
                event_date=TODAY - timedelta(days=9),
                place=0,
            )
        )
        db.commit()
    assert order("/shop", r'href="/shop/items/(\w{26})"') == ids
    # The result with the smaller id belongs to the second of the two people.
    assert order("/results", r'href="/athletes/(\w{26})#results"') == list(reversed(ids))


def test_who_owes_needs_the_right_to_payments(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Дім", [seed.coach.id])
    plan = _plan(admin_client, None, "Місяць")
    _membership(admin_client, athlete(admin_client, "Перший", home), plan, price="900")
    _membership(admin_client, athlete(admin_client, "Другий", home), plan, price="0")
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "report", "read")
    set_level(admin_client, seed, "membership", "read")
    set_level(admin_client, seed, "membership.payment", "none")
    report = {
        "dataset": "athletes",
        "columns": ["name"],
        "filters": {"membership_state": "debtors"},
    }

    def rows() -> int:
        r = coach_client.post("/api/v1/reports/run", json=report)
        assert r.status_code == 200, r.text
        return int(r.json()["total"])

    assert "tab=debtors" not in coach_client.get("/membership").text
    for url in ("/membership?tab=debtors", "/api/v1/membership?tab=debtors"):
        refused = coach_client.get(url)
        assert refused.status_code == 403 and "Перший" not in refused.text
    # The same fact is not given away by a filter: of a report, of the list of athletes.
    assert rows() == 0
    assert 'value="debtors"' not in coach_client.get("/reports?k=memberships").text
    page = coach_client.get("/athletes?f.membership_state=debtors").text
    assert 'value="debtors"' not in page and "Перший" in page and "Другий" in page
    assert "data-debt" not in coach_client.get("/").text

    set_level(admin_client, seed, "membership.payment", "read")
    page = coach_client.get("/membership?tab=debtors").text
    assert _names(page) == ["Перший"]
    assert [m["price"] for m in coach_client.get("/api/v1/membership?tab=debtors").json()]
    assert rows() == 1
    page = coach_client.get("/athletes?f.membership_state=debtors").text
    assert "Перший" in page and "Другий" not in page


def test_an_opened_row_leads_where_its_name_does(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    a = athlete(admin_client, "Рядок", home)
    m = _membership(admin_client, a, _plan(admin_client, None, "Місяць"), price="900")
    r = admin_client.post(f"/api/v1/membership/{m['id']}/payments", json={"amount": "100"})
    assert r.status_code == 201, r.text
    item = _item(admin_client, "Капа", category="protection", sizes=[])
    _order(admin_client, item["id"], athlete_id=a)
    for url, target, times in (
        ("/membership/summary", f"/membership/{m['id']}", 2),
        ("/shop/orders", f"/shop/items/{item['id']}", 1),
        ("/reports?k=contacts", f"/athletes/{a}", 1),
    ):
        html = admin_client.get(url).text
        inside = re.findall(rf'<a [^>]*href="{re.escape(target)}"[^>]*data-open-row', html)
        assert len(inside) == times, url
