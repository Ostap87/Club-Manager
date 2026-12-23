"""How to pay the club: entered by an administrator, shown in the cabinet, closed to
everybody else."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import AuditLog, Role
from app.modules.athletes.models import MemberClub
from app.modules.membership.models import Membership, MembershipPlan, PaymentDetails
from app.modules.notifications.models import Delivery
from tests.api.conftest_b import club, disable_module
from tests.api.test_portal import TODAY, _athlete, _born, _invite, _join
from tests.conftest import Seed, add_user
from tests.unit.test_payment_details import iban

API = "/api/v1/membership/payment-details"
PAGE = "/admin/payment-details"
CARD = "4111111111111111"


def _put(client: TestClient, expect: int = 200, **body: Any) -> Any:
    r = client.put(API, json=body)
    assert r.status_code == expect, r.text
    return r.json()


def _parent(app: FastAPI, admin: TestClient, last: str, name: str, club_: str | None = None) -> Any:
    aid = _athlete(admin, last, _born(10), club_)
    return aid, _join(app, _invite(admin, aid, "parent")["url"], name)


def _cards(client: TestClient, aid: str) -> dict[str, Any]:
    r = client.get(f"/api/v1/my/athletes/{aid}/cards/payment")
    assert r.status_code == 200, r.text
    return {c["key"]: c["data"] for c in r.json()}


def test_an_administrator_fills_it_in_and_the_parent_copies_it(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    aid, parent = _parent(app, admin_client, "Платник", "platnyk")
    # Nothing is filled in: no block in the cabinet, an invitation for the administrator.
    assert _cards(parent, aid) == {}
    assert "data-pay-value" not in parent.get("/my/payment").text
    assert 'href="/my/payment"' not in parent.get("/my").text  # an empty page is not offered
    assert "data-pay-empty" in admin_client.get(PAGE).text
    assert "data-pay-details-invite" in admin_client.get("/membership").text

    number = iban()
    form = {
        "recipient": "ФОП Приклад",
        "iban": f" {number[:4].lower()} {number[4:14]}-{number[14:]} ",
        "tax_code": "1234567890",
        "bank": "Приклад Банк",
        "purpose": "Тренування, {Спортсмен}, {місяць}",
        "card_number": "4111 1111 1111 1111",
        "pay_url": "https://pay.example.com/club",
        "note": "Можна готівкою",
    }
    r = admin_client.post(PAGE, data=form, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == PAGE
    row = db.scalar(select(PaymentDetails))
    assert row is not None and (row.iban, row.card_number) == (number, CARD)
    assert row.purpose == "Тренування, {name}, {month}"
    shown = admin_client.get(PAGE).text
    assert "{спортсмен}" in shown and "4111 1111 1111 1111" in shown
    assert "data-pay-empty" not in shown
    assert "data-pay-details-invite" not in admin_client.get("/membership").text

    page = parent.get("/my/payment").text
    for value in (number, CARD, "1234567890", "ФОП Приклад", "Приклад Банк"):
        assert f'data-copy="{value}"' in page, value
    assert 'href="https://pay.example.com/club" target="_blank" rel="noopener noreferrer"' in page
    assert "Можна готівкою" in page and "pay.example.com" in page
    data = _cards(parent, aid)["payment_details"]
    assert data["iban"] == number and "Платник Тест" in data["purpose"]
    assert "{" not in data["purpose"] and str(TODAY.year) in data["purpose"]
    assert 'href="/my/payment"' in parent.get("/my").text

    # Emptied again: nothing is shown, the row and the history stay.
    assert _put(admin_client)["filled"] is False
    assert _cards(parent, aid) == {}
    entries = db.scalars(
        select(AuditLog).where(AuditLog.entity_type == "membership_payment_details")
    ).all()
    assert [e.action for e in entries] == ["create", "update"]
    assert entries[1].changes["iban"] == [number, None]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("iban", "UA00" + "1" * 25),
        ("card_number", "4111111111111112"),
        ("tax_code", "123"),
        ("pay_url", "http://pay.example.com"),
        ("purpose", "Оплата {хто}"),
        ("purpose", "Оплата {"),
        ("note", "x" * 501),
    ],
)
def test_a_mistake_is_named_and_nothing_is_saved(
    admin_client: TestClient, db: Session, field: str, value: str
) -> None:
    assert list(_put(admin_client, 422, **{field: value})["errors"]) == [field]
    r = admin_client.post(PAGE, data={field: value, "bank": "Приклад Банк"})
    assert r.status_code == 422 and f'id="{field}-error"' in r.text
    assert "Приклад Банк" in r.text  # what was typed stays
    assert db.scalar(select(PaymentDetails)) is None


def test_a_member_club_with_an_account_of_its_own(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    south, north = club(admin_client, "Південь"), club(admin_client, "Північ")
    a, mom_a = _parent(app, admin_client, "Південний", "mom_a", south)
    b, mom_b = _parent(app, admin_client, "Північний", "mom_b", north)
    _put(admin_client, iban=iban(), bank="Спільний")
    _put(admin_client, member_club_id=south, card_number=CARD)
    # The set of the club replaces the common one as a whole: accounts do not mix.
    own = _cards(mom_a, a)["payment_details"]
    assert (own["card_number"], own["iban"], own["bank"]) == (CARD, None, None)
    assert _cards(mom_b, b)["payment_details"]["bank"] == "Спільний"
    listed = admin_client.get(API).json()
    assert [(x["member_club_name"], x["filled"]) for x in listed] == [
        (None, True),
        ("Південь", True),
        ("Північ", False),
    ]
    assert "data-pay-own" in admin_client.get(f"{PAGE}?club={north}").text
    # The club is deleted: its athletes are without a club and pay by the common set.
    r = admin_client.post(f"/admin/member-clubs/{south}/delete", follow_redirects=False)
    assert r.status_code == 303
    assert _cards(mom_a, a)["payment_details"]["bank"] == "Спільний"
    # A member club of nobody, or gone.
    assert admin_client.get(f"{PAGE}?club=NOPE").status_code == 404
    _put(admin_client, 404, member_club_id="NOPE", card_number=CARD)


def test_the_debt_the_month_and_the_line_of_the_first_page(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    aid, parent = _parent(app, admin_client, "Боржник", "borzhnyk")
    _put(admin_client, card_number=CARD)
    plan = MembershipPlan(club_id=seed.club.id, name="Місяць", price=Decimal("1200"))
    db.add(plan)
    db.flush()
    start = (TODAY.replace(day=1) - timedelta(days=1)).replace(day=20)  # last month
    db.add(
        Membership(
            club_id=seed.club.id,
            athlete_id=aid,
            plan_id=plan.id,
            start_date=start,
            end_date=TODAY + timedelta(days=40),
            price=Decimal("1200.50"),
        )
    )
    db.commit()
    cards = _cards(parent, aid)
    assert cards["membership"]["to_pay"] == "1200.50"
    assert str(start.year) in cards["payment_details"]["purpose"]
    lines = parent.get(f"/api/v1/my/athletes/{aid}/summary").json()["lines"]
    debt = [x for x in lines if x["tone"] == "danger"]
    assert len(debt) == 1 and "200,50" in debt[0]["text"]
    assert debt[0]["href"] == f"/my/payment?a={aid}"
    assert 'data-copy="1200.50"' in parent.get("/my/payment").text


def test_everybody_else_is_refused(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    aid, parent = _parent(app, admin_client, "Свій", "sviy_p")
    other, _ = _parent(app, admin_client, "Чужий", "chuzhyi_p")
    _put(admin_client, card_number=CARD)
    for client in (coach_client, parent):
        assert client.get(API).status_code == 403
        assert client.put(API, json={"card_number": None}).status_code == 403
        assert client.get(PAGE).status_code == 403
        assert client.post(PAGE, data={"note": "x"}).status_code == 403
    assert "/admin/payment-details" not in coach_client.get("/membership").text
    with TestClient(app) as guest:
        assert guest.get(API).status_code == 401
        assert guest.get("/api/v1/my/athletes/x/cards/payment").status_code == 401
        for path in (PAGE, "/my/payment", "/club"):
            assert CARD not in guest.get(path).text
    # An athlete of another family, by the page and by the API.
    assert parent.get(f"/api/v1/my/athletes/{other}/cards/payment").status_code == 404
    assert "Чужий" not in parent.get(f"/my/payment?a={other}").text
    db.expire_all()
    assert db.scalars(select(PaymentDetails.card_number)).all() == [CARD]
    # The club keeps the memberships out of the cabinets: so are the details.
    disable_module(admin_client, "membership", "athlete")
    assert _cards(parent, aid) == {}


def test_another_club_has_its_own(app: FastAPI, admin_client: TestClient, db: Session) -> None:
    from app.core.models import Club

    foreign = Club(name="Інший", slug="inshyi")
    db.add(foreign)
    db.flush()
    theirs = MemberClub(club_id=foreign.id, name="Їхній", sort_order=1)
    db.add(theirs)
    db.flush()
    db.add(PaymentDetails(club_id=foreign.id, note="Їхні реквізити"))
    db.add(PaymentDetails(club_id=foreign.id, member_club_id=theirs.id, note="Їхні"))
    db.commit()
    aid, parent = _parent(app, admin_client, "Наш", "nash_p")
    assert _cards(parent, aid) == {}
    assert [x["filled"] for x in admin_client.get(API).json()] == [False]
    _put(admin_client, 404, member_club_id=theirs.id, note="x")


def test_the_other_administrators_are_told_without_the_values(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    second = add_user(db, seed.club, "admin2", "Second-Admin-2026", Role.ADMIN)
    db.commit()
    _put(admin_client, card_number=CARD)
    _put(admin_client, card_number=CARD)  # nothing changed: nothing to tell
    db.expire_all()
    told = db.scalars(select(Delivery).where(Delivery.kind == "payment_details")).all()
    assert [d.recipient_user_id for d in told] == [second.id]
    assert told[0].link == PAGE and CARD not in f"{told[0].title}{told[0].body}"


def test_the_page_of_the_club_leads_to_the_details(admin_client: TestClient) -> None:
    assert f'href="{PAGE}"' in admin_client.get("/club/edit").text
    disable_module(admin_client, "membership")
    assert "data-payment-link" not in admin_client.get("/club/edit").text
