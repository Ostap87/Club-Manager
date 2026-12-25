"""The payments in the family's cabinet: what is shown (the day, the sum, the way, which
membership) and what never is (the staff's note, who recorded it), whose they are, and the
rule for an athlete under 18. And the debt in the staff's payment dialog."""

from __future__ import annotations

import re
from datetime import timedelta
from html import unescape
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.rbac.service import PermissionService
from app.modules.membership.service import PAYMENT
from tests.api.conftest_b import athlete, club, read_by_people, set_level, without_ids
from tests.api.test_attendance_qr import _at
from tests.api.test_cabinet_minor import Teen
from tests.api.test_membership_money import API, _m, _pay, _plan
from tests.api.test_payment_details import _cards, _parent
from tests.api.test_portal import TODAY
from tests.conftest import Seed, page_csrf

SECRET = "дала готівкою тренеру"


def _text(html: str) -> str:
    return unescape(html).replace("\xa0", " ").replace("\u202f", " ")


def _paid(admin: TestClient, who: str, *payments: tuple[str, int], **extra: Any) -> str:
    """A membership with payments (sum, how many days ago)."""
    m = _m(admin, who, extra.pop("plan", None) or _plan(admin), **extra)
    for amount, ago in payments:
        day = (TODAY - timedelta(days=ago)).isoformat()
        r = _pay(admin, m["id"], amount, paid_on=day, method="transfer", note=SECRET)
        assert r.status_code == 201, r.text
    return str(m["id"])


def _block(html: str) -> str:
    found = re.search(r'data-portal-card="payments".*?</section>', html, re.S)
    assert found
    return _text(found.group(0))


def test_a_parent_sees_what_was_paid(app: FastAPI, admin_client: TestClient) -> None:
    aid, parent = _parent(app, admin_client, "Платник", "platnyk")
    other, _stranger = _parent(app, admin_client, "Чужий", "chuzhyi")
    # Without a membership there is nothing to tell; with one, that nothing is paid yet.
    assert "payments" not in _cards(parent, aid)
    plan = _plan(admin_client)
    m = _paid(admin_client, aid, plan=plan, start_date=TODAY.isoformat())
    assert "Оплат ще немає" in _block(parent.get("/my/payment").text)
    assert _cards(parent, aid)["payments"] == {"payments": []}

    for amount, ago in (("700", 3), ("300", 1)):
        day = (TODAY - timedelta(days=ago)).isoformat()
        body = {"paid_on": day, "method": "transfer", "note": SECRET}
        assert _pay(admin_client, m, amount, **body).status_code == 201
    _paid(admin_client, other, ("555", 1), plan=plan)
    html = parent.get("/my/payment").text
    block = _block(html)
    assert block.index("300 ₴") < block.index("700 ₴")  # the newest first
    assert f"{TODAY - timedelta(days=3):%d.%m.%Y} · Переказ" in block
    assert f"Місячний, {TODAY:%d.%m.%Y} – " in block
    data = _cards(parent, aid)["payments"]["payments"]
    assert [p["amount"] for p in data] == ["300.00", "700.00"]
    assert set(data[0]) == {
        "paid_on",
        "amount",
        "currency",
        "method",
        "plan",
        "starts_on",
        "ends_on",
    }
    # Neither the note, nor who recorded it, nor another family's payment, on page or API.
    cards = without_ids(_cards(parent, aid))
    for hidden in (SECRET, "Admin", "555 ₴", "555.00", "555,00"):
        assert hidden not in _text(html) + cards, hidden
    assert "300 ₴" in read_by_people(html)
    assert "555" not in read_by_people(html) + cards
    assert parent.get(f"/api/v1/my/athletes/{other}/cards/payment").status_code in (403, 404)


def test_a_deleted_payment_is_gone_and_old_ones_are_folded(
    app: FastAPI, admin_client: TestClient
) -> None:
    aid, parent = _parent(app, admin_client, "Давній", "davnii")
    many = [(str(100 + i), i) for i in range(9)]
    m = _paid(admin_client, aid, *many)
    listed = admin_client.get(f"{API}/{m}/payments").json()
    gone = next(p["id"] for p in listed if float(p["amount"]) == 108)
    assert admin_client.delete(f"{API}/payments/{gone}").status_code == 204
    block = _block(parent.get("/my/payment").text)
    assert block.count("data-paid") == 8 and "108 ₴" not in block
    recent, older = block.split("data-portal-older")
    assert recent.count("data-paid") == 6 and "Давніші оплати (2)" in older


def test_a_minor_with_a_parents_cabinet_does_not_see_the_payments(
    app: FastAPI, admin_client: TestClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    _at(monkeypatch, "12:00")
    teen = Teen(app, admin_client, seed)
    _paid(admin_client, teen.id, ("450", 1))
    # Nobody else in the family has a cabinet: the same rule as for the debt.
    assert "450 ₴" in _block(teen.me.get(f"/my/payment?a={teen.id}").text)
    mum = teen.parent()
    block = _block(teen.me.get(f"/my/payment?a={teen.id}").text)
    assert "Оплату бачать батьки" in block and "data-paid" not in block
    assert "450 ₴" not in block and "450" not in read_by_people(block)
    assert _cards(teen.me, teen.id)["payments"] == {"parents_pay": True}
    assert "450 ₴" in _block(mum.get(f"/my/payment?a={teen.id}").text)


def _dialog(html: str) -> str:
    found = re.search(r"<dialog[^>]*data-pay-dialog.*?</dialog>", html, re.S)
    assert found
    return _text(found.group(0))


def test_the_dialog_names_the_debt_and_leaves_the_field_empty(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    who = athlete(admin_client, "Боржник", club(admin_client, "Мій", [seed.coach.id]))
    m = _paid(admin_client, who, ("450.50", 1))
    for page in (f"/membership/{m}", "/membership?tab=debtors"):
        dialog = _dialog(admin_client.get(page).text)
        assert "Борг за цей абонемент: 749,50 ₴" in dialog, page
        assert 'data-sum="749.50"' in dialog and "Увесь борг" in dialog
        field = re.search(r'<input[^>]*name="amount"[^>]*>', dialog)
        assert field and 'value=""' in field.group(0)
    # Who may record a payment but not read payments is not told the sum.
    set_level(admin_client, seed, "membership", "read")
    set_level(admin_client, seed, "membership.payment", "write")
    assert "data-pay-debt" in _dialog(coach_client.get("/membership").text)
    can_read = PermissionService.can_read
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(PermissionService, "can_read", lambda s, r: r != PAYMENT and can_read(s, r))
        html = coach_client.get("/membership").text
    assert "data-pay-debt" not in _dialog(html) and "749,50" not in _text(html)
    # Paid in full: nothing to fill in.
    assert _pay(admin_client, m, "749.50").status_code == 201
    assert "data-pay-debt" not in _dialog(admin_client.get(f"/membership/{m}").text)


def test_the_term_is_the_one_of_the_card(app: FastAPI, admin_client: TestClient) -> None:
    """A frozen membership ends later: one date on the whole page. Each payment is in the
    currency of its membership."""
    aid, parent = _parent(app, admin_client, "Зимовий", "zymovyi")
    euro = _plan(admin_client, "Збори", "30", currency="EUR")
    start = TODAY - timedelta(days=5)
    m = _paid(admin_client, aid, ("12.50", 1), plan=euro, start_date=start.isoformat())
    freeze = {"start_date": TODAY.isoformat(), "end_date": (TODAY + timedelta(9)).isoformat()}
    r = admin_client.post(f"{API}/{m}/freezes", json=freeze)
    assert r.status_code == 201, r.text
    cards = _cards(parent, aid)
    [paid] = cards["payments"]["payments"]
    assert paid["ends_on"] == cards["membership"]["ends_on"]
    assert paid["ends_on"] != admin_client.get(f"{API}/{m}").json()["end_date"]
    assert paid["currency"] == "EUR" and "12,50 €" in _block(parent.get("/my/payment").text)


def test_the_answer_is_good_for_the_sum_that_was_asked_about(admin_client: TestClient) -> None:
    """«Save all the same» for 5000 does not record 50 000 without a question."""
    who = athlete(admin_client, "Щедрий", club(admin_client, "Дім"))
    m = _paid(admin_client, who)
    data = {"csrf_token": page_csrf(admin_client, f"/membership/{m}"), "method": "cash"}
    data |= {"paid_on": TODAY.isoformat(), "next": f"/membership/{m}"}

    def pay(amount: str, confirm: str = "") -> str:
        form = {**data, "amount": amount, "confirm": confirm}
        html = admin_client.post(f"/membership/{m}/payments", data=form).text
        found = re.search(r'name="confirm" value="([^"]+)"', html)
        return found.group(1) if found else ""

    token = pay("5000")
    assert token
    other = pay("50000", token)
    assert other and other != token
    assert admin_client.get(f"{API}/{m}/payments").json() == []
    assert pay("50000", other) == ""
    assert [p["amount"] for p in admin_client.get(f"{API}/{m}/payments").json()] == ["50000.00"]
