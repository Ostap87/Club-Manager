"""A payment is a part of its membership: whoever cannot open the membership can neither
read, nor record, nor remove its payments, by the page or by a direct request."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.membership.models import Payment
from tests.api.conftest_b import athlete, club, set_level
from tests.api.test_membership_money import API, _m, _pay, _plan
from tests.conftest import Seed, page_csrf


@pytest.fixture
def paid(admin_client: TestClient, seed: Seed) -> tuple[str, str]:
    """A membership of the coach's own athlete, and its payment."""
    person = athlete(admin_client, "Платник", club(admin_client, "Північ", [seed.coach.id]))
    m = _m(admin_client, person, _plan(admin_client))["id"]
    answer = _pay(admin_client, m, "100")
    assert answer.status_code == 201, answer.text
    set_level(admin_client, seed, "membership.payment", "write")
    return m, str(answer.json()["id"])


def _count(db: Session) -> int:
    db.expire_all()
    return len(db.scalars(select(Payment).where(Payment.deleted_at.is_(None))).all())


def test_no_membership_no_payment(
    admin_client: TestClient,
    coach_client: TestClient,
    db: Session,
    seed: Seed,
    paid: tuple[str, str],
) -> None:
    m, payment = paid
    set_level(admin_client, seed, "membership", "none")
    assert coach_client.get(f"/membership/{m}").status_code == 403
    assert _pay(coach_client, m, "50").status_code == 403
    assert coach_client.get(f"{API}/{m}/payments").status_code == 403
    assert coach_client.delete(f"{API}/payments/{payment}").status_code == 403
    token = page_csrf(coach_client, "/account/password")
    r = coach_client.post(
        f"/membership/{m}/payments",
        data={"amount": "50", "csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code == 403
    assert _count(db) == 1


def test_reading_the_membership_is_enough_with_the_right_to_payments(
    admin_client: TestClient,
    coach_client: TestClient,
    db: Session,
    seed: Seed,
    paid: tuple[str, str],
) -> None:
    m, payment = paid
    set_level(admin_client, seed, "membership", "read")
    assert _pay(coach_client, m, "50").status_code == 201
    assert len(coach_client.get(f"{API}/{m}/payments").json()) == 2
    # Removing one is the administrators' alone.
    assert coach_client.delete(f"{API}/payments/{payment}").status_code == 403
    assert _count(db) == 2


def test_an_order_needs_the_right_to_the_goods_too(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    """The same rule in the shop: it was so already."""
    set_level(admin_client, seed, "shop.order", "write")
    set_level(admin_client, seed, "shop.item", "none")
    assert coach_client.get("/api/v1/shop/orders").status_code == 403
    assert coach_client.post("/api/v1/shop/orders", json={"item_id": "x"}).status_code == 403
