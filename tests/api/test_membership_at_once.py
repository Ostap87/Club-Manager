"""Two people at the same membership: payments recorded at the same moment, and the form
saved from a page that somebody else's change has left behind."""

from __future__ import annotations

import re
from collections import Counter
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.api.test_at_once import _headers, _together, live  # noqa: F401  (a fixture)
from tests.api.test_membership_discounts import MOTHER, issue, person, plan_, rule_
from tests.api.test_membership_money import API, _m, _pay, _plan
from tests.api.test_portal import _athlete, _born
from tests.conftest import club_day, page_csrf

STALE = "Ця сторінка застаріла"


def _new(client: TestClient, **extra: Any) -> dict[str, Any]:
    return _m(client, _athlete(client, "Черговий", _born(20)), _plan(client), **extra)


def _get(client: TestClient, m: dict[str, Any]) -> dict[str, Any]:
    r = client.get(f"{API}/{m['id']}")
    assert r.status_code == 200, r.text
    return dict(r.json())


# ---- payments ---------------------------------------------------------------------------


def _pay_all(client: TestClient, url: str, m: dict[str, Any], bodies: list[Any]) -> Any:
    asks = [("POST", f"{API}/{m['id']}/payments", b) for b in bodies]
    return _together(url, asks, _headers(client))


def test_one_payment_recorded_by_many_at_once(admin_client: TestClient, live: str) -> None:  # noqa: F811
    """Also a part of the price: there only the similar payment is in the way."""
    for amount in ("1200", "300"):
        m = _new(admin_client)
        answers = _pay_all(admin_client, live, m, [{"amount": amount}] * 6)
        assert Counter(a.status_code for a in answers) == {201: 1, 409: 5}
        asked = next(a.json() for a in answers if a.status_code == 409)
        assert "payment_duplicate" in asked["reasons"] and len(asked["ids"]) == 1
        assert _get(admin_client, m)["paid"] == f"{amount}.00"
        # A second real payment is still possible, when somebody says so.
        assert _pay(admin_client, m["id"], amount, confirm=True).status_code == 201


def test_different_payments_at_once_are_asked_about_the_debt(
    admin_client: TestClient,
    live: str,  # noqa: F811
) -> None:
    m = _new(admin_client)
    bodies = [{"amount": str(n)} for n in (700, 710, 720, 730, 740)]
    answers = _pay_all(admin_client, live, m, bodies)
    assert Counter(a.status_code for a in answers) == {201: 1, 409: 4}
    assert {a.json()["detail"] for a in answers if a.status_code == 409} == {"payment_over_debt"}


def test_confirmed_payments_at_once_are_all_recorded(admin_client: TestClient, live: str) -> None:  # noqa: F811
    m = _new(admin_client)
    answers = _pay_all(admin_client, live, m, [{"amount": "100", "confirm": True}] * 4)
    assert Counter(a.status_code for a in answers) == {201: 4}
    assert _get(admin_client, m)["paid"] == "400.00"


def test_a_payment_and_the_deletion_of_its_membership_at_once(
    admin_client: TestClient,
    live: str,  # noqa: F811
) -> None:
    """One of the two: money never goes out of the books with a deleted membership."""
    for _ in range(4):
        m = _new(admin_client)
        asks = [
            ("POST", f"{API}/{m['id']}/payments", {"amount": "1200"}),
            ("DELETE", f"{API}/{m['id']}", None),
        ]
        paid, gone = _together(live, asks, _headers(admin_client))
        assert (paid.status_code == 201) != (gone.status_code == 204), (paid.text, gone.text)


# ---- the form ---------------------------------------------------------------------------


def _edit(html: str) -> str:
    """The form of the membership itself: the page has others with the same fields."""
    return next(f for f in html.split("<form")[1:] if 'name="was"' in f).split("</form>", 1)[0]


def _form(client: TestClient, m: dict[str, Any]) -> dict[str, str]:
    """What the browser would send from the page as it is now, nothing typed."""
    page = f"/membership/{m['id']}"
    html = _edit(client.get(page).text)
    out = {"csrf_token": page_csrf(client, page), "plan_id": m["plan_id"]}
    for tag in re.findall(r"<input[^>]*>", html):
        name, value = re.search(r' name="([^"]+)"', tag), re.search(r' value="([^"]*)"', tag)
        if name and 'type="checkbox"' not in tag and name[1] not in out:
            out[name[1]] = value[1] if value else ""
    return out


def _send(client: TestClient, m: dict[str, Any], form: dict[str, str]) -> Any:
    return client.post(f"/membership/{m['id']}", data=form, follow_redirects=False)


def _typed(html: str, name: str) -> str:
    found = re.search(rf'<input[^>]* name="{name}"[^>]* value="([^"]*)"', _edit(html))
    assert found, name
    return found[1]


@pytest.mark.parametrize("what", ["price", "end_date", "note", "plan_id", "sessions_total"])
def test_an_old_page_writes_over_nothing(admin_client: TestClient, what: str) -> None:
    m = _new(admin_client)
    form = _form(admin_client, m)
    new = {
        "price": "900.00",
        "end_date": (club_day() + timedelta(days=50)).isoformat(),
        "note": "Домовились",
        "plan_id": _plan(admin_client, "Інший"),
        "sessions_total": 8,
    }[what]
    assert admin_client.patch(f"{API}/{m['id']}", json={what: new}).status_code == 200
    before = _get(admin_client, m)
    assert before[what] == new
    typed_end = (club_day() + timedelta(days=40)).isoformat()
    r = _send(admin_client, m, form | {"end_date": typed_end, "note": "Моя примітка"})
    assert r.status_code == 422 and STALE in r.text and "data-now" in r.text
    assert _get(admin_client, m) == before
    # What was typed is there, and saving again is an answer: the page is a fresh one.
    assert _typed(r.text, "note") == "Моя примітка" and _typed(r.text, "end_date") == typed_end
    again = form | {"end_date": typed_end, "note": "Моя примітка", "was": _typed(r.text, "was")}
    assert _send(admin_client, m, again).status_code == 303
    after = _get(admin_client, m)
    assert (after["note"], after["end_date"]) == ("Моя примітка", typed_end)


def test_a_fresh_page_saves_and_a_refusal_keeps_its_mark(admin_client: TestClient) -> None:
    m = _new(admin_client)
    form = _form(admin_client, m)
    r = _send(admin_client, m, form | {"price": "-5"})
    assert r.status_code == 422 and STALE not in r.text
    assert _typed(r.text, "was") == form["was"]
    # An emptied field stays empty beside somebody else's text.
    admin_client.patch(f"{API}/{m['id']}", json={"note": "Чуже"})
    r = _send(admin_client, m, form)
    assert r.status_code == 422 and _typed(r.text, "note") == "" and "Чуже" in r.text
    assert _send(admin_client, m, _form(admin_client, m) | {"price": "800"}).status_code == 303
    assert _get(admin_client, m)["price"] == "800.00"


def test_a_page_of_before_the_update(admin_client: TestClient) -> None:
    m = _new(admin_client)
    form = _form(admin_client, m)
    form.pop("was", None)
    r = _send(admin_client, m, form | {"note": "Моя примітка"})
    assert r.status_code == 422 and STALE in r.text
    assert _typed(r.text, "note") == "Моя примітка"
    r = _send(admin_client, m, form | {"was": _typed(r.text, "was"), "note": "Моя примітка"})
    assert r.status_code == 303 and _get(admin_client, m)["note"] == "Моя примітка"


def test_a_discount_taken_away_meanwhile(admin_client: TestClient) -> None:
    person(admin_client, "Перша", None, MOTHER)
    second = person(admin_client, "Друга", None, MOTHER)
    given = rule_(admin_client, value="10")
    m = issue(admin_client, second, plan_(admin_client), discount_rule_id=given["id"])
    form = _form(admin_client, m) | {"base_price": "777"}
    r = admin_client.patch(f"{API}/{m['id']}", json={"discount_rule_id": None})
    assert r.status_code == 200, r.text
    r = _send(admin_client, m, form)
    assert r.status_code == 422 and STALE in r.text
    assert _typed(r.text, "price") == "777"  # the price has one field now


def test_the_api_takes_the_mark_when_it_is_sent(admin_client: TestClient) -> None:
    m = _new(admin_client)
    url = f"{API}/{m['id']}"
    seen = _get(admin_client, m)["seen"]
    assert m["seen"] == seen
    r = admin_client.patch(url, json={"price": "900", "was": seen})
    assert r.status_code == 200 and r.json()["seen"] == _get(admin_client, m)["seen"] != seen
    r = admin_client.patch(url, json={"price": "1000", "was": seen})
    assert r.status_code == 422 and r.json()["errors"] == {"_": "membership.error.stale"}
    assert _get(admin_client, m)["price"] == "900.00"
    assert admin_client.patch(url, json={"price": "1000"}).status_code == 200  # as before


def test_corrections_at_the_same_moment(admin_client: TestClient, live: str) -> None:  # noqa: F811
    m = _new(admin_client)
    seen = _get(admin_client, m).get("seen")
    asks = [("PATCH", f"{API}/{m['id']}", {"price": str(n), "was": seen}) for n in range(901, 907)]
    answers = _together(live, asks, _headers(admin_client))
    assert Counter(a.status_code for a in answers) == {200: 1, 422: 5}
    won = next(a.json()["price"] for a in answers if a.status_code == 200)
    assert _get(admin_client, m)["price"] == won
