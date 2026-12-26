"""How to pay the club: entered by an administrator or somebody who was given the right,
shown in the cabinet, closed to everybody else."""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.i18n import get_translator
from app.core.models import AuditLog, Role, UserClub
from app.core.rbac.defaults import BUILT_IN
from app.core.rbac.permissions import Level, resources
from app.core.rbac.presets import PRESETS, level_for
from app.modules.athletes.models import Athlete, MemberClub, member_club_coach
from app.modules.membership.audit import ENTITIES
from app.modules.membership.models import Membership, MembershipPlan, PaymentDetails
from app.modules.membership.payment_details import PaymentDetailsService
from app.modules.membership.portal import details_card
from app.modules.notifications.models import Delivery
from tests.api.conftest_b import club, disable_module
from tests.api.test_admin import set_level
from tests.api.test_portal import TODAY, _athlete, _born, _invite, _join
from tests.conftest import Seed, add_user, web_login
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


def _own_line(client: TestClient) -> bool:
    return "data-pay-details-invite" in client.get("/membership").text


def test_the_invitation_stays_until_everybody_is_told(admin_client: TestClient) -> None:
    south, north = club(admin_client, "Південь"), club(admin_client, "Північ")
    assert _own_line(admin_client)
    _put(admin_client, member_club_id=south, card_number=CARD)
    assert _own_line(admin_client)  # the athletes of the other club are told nothing
    _put(admin_client, member_club_id=north, card_number=CARD)
    assert not _own_line(admin_client)  # every club has its own
    _put(admin_client, member_club_id=north)
    assert _own_line(admin_client)
    _put(admin_client, note="На рецепції")
    assert not _own_line(admin_client)  # the common set is enough


def test_no_invitation_while_the_cabinets_show_no_memberships(admin_client: TestClient) -> None:
    disable_module(admin_client, "membership", "athlete")
    assert not _own_line(admin_client)


def _version(client: TestClient) -> str:
    found = re.search(r'name="version" value="([^"]*)"', client.get(PAGE).text)
    assert found
    return found.group(1)


def test_an_old_open_page_does_not_put_the_old_account_back(
    admin_client: TestClient, db: Session
) -> None:
    empty = _version(admin_client)
    assert empty == ""
    _put(admin_client, card_number=CARD)
    # A page opened before the first save, and one opened before the second.
    r = admin_client.post(PAGE, data={"note": "old", "version": empty}, follow_redirects=False)
    assert r.status_code == 409 and "data-pay-changed" in r.text
    assert "4111 1111 1111 1111" in r.text and ">old<" not in r.text  # what is there now
    before = _version(admin_client)
    now = _put(admin_client, iban=iban())["version"]
    assert now != before
    old = {"card_number": CARD, "version": before}
    assert admin_client.post(PAGE, data=old, follow_redirects=False).status_code == 409
    assert _put(admin_client, 422, **old)["errors"] == {"version": "membership.error.pay_changed"}
    db.expire_all()
    assert db.scalars(select(PaymentDetails.iban)).all() == [iban()]
    # With the state that was read last it is saved; a mistake keeps that state.
    r = admin_client.post(PAGE, data={"tax_code": "1", "version": now})
    assert r.status_code == 422 and f'name="version" value="{now}"' in r.text
    r = admin_client.post(PAGE, data={**old, "version": now}, follow_redirects=False)
    assert r.status_code == 303


@pytest.mark.parametrize("version", [None, ""])
def test_two_first_saves_at_once(
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
    version: str | None,
) -> None:
    """The other save comes in after this one has looked: no second row and no crash."""
    _put(admin_client, card_number=CARD)
    look = PaymentDetailsService._locked
    looks: list[int] = []

    def late(self: PaymentDetailsService, club: MemberClub | None) -> PaymentDetails | None:
        looks.append(1)
        return None if len(looks) == 1 else look(self, club)

    monkeypatch.setattr(PaymentDetailsService, "_locked", late)
    body = {"note": "x", "version": version}
    if version is None:
        assert _put(admin_client, **body)["note"] == "x"
    else:
        assert "version" in _put(admin_client, 422, **body)["errors"]
    db.expire_all()
    [row] = db.scalars(select(PaymentDetails)).all()
    assert row.card_number == (None if version is None else CARD) and len(looks) == 2


def test_a_purpose_saved_by_the_api_is_saved_again_from_the_page(
    admin_client: TestClient, db: Session
) -> None:
    text = "x" * (160 - 14) + "{name} {month}"
    assert len(text) == 160
    _put(admin_client, purpose=text, note="x")
    page = admin_client.get(PAGE).text
    shown = re.search(r'<input[^>]*name="purpose"[^>]*>', page)
    assert shown is not None
    value = re.search(r'value="([^"]*)"', shown.group(0))
    limit = re.search(r'maxlength="(\d+)"', shown.group(0))
    assert value and limit and 160 < len(value.group(1)) <= int(limit.group(1))
    form = {"purpose": value.group(1), "note": "y", "version": _version(admin_client)}
    assert admin_client.post(PAGE, data=form, follow_redirects=False).status_code == 303
    assert db.scalars(select(PaymentDetails.purpose)).all() == [text]
    errors = _put(admin_client, 422, purpose="x" + text)["errors"]
    assert errors == {"purpose": "membership.error.too_long"}


def test_the_change_log_leads_to_the_right_set(admin_client: TestClient, db: Session) -> None:
    south = club(admin_client, "Південь")
    _put(admin_client, card_number=CARD)
    _put(admin_client, member_club_id=south, note="Своє")
    for row in db.scalars(select(PaymentDetails)).all():
        entity = next(e for e in ENTITIES if e.table == "membership_payment_details")
        assert entity.url is not None
        r = admin_client.get(entity.url(row.id), follow_redirects=False)
        want = f"{PAGE}?club={south}" if row.member_club_id else PAGE
        assert r.status_code == 303 and r.headers["location"] == want
    assert admin_client.get(f"{PAGE}?id=NOPE", follow_redirects=False).headers["location"] == PAGE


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
    said = f"{told[0].title} {told[0].body}"
    assert CARD not in said and "Для всього клубу" in said
    # The super-administrator is not named to the others, and who may not open the page is
    # not sent to it.
    assert seed.admin.display_name not in said and "Автор" not in said
    assert told[0].link is None
    _give(admin_client, second.id, "write")
    _put(admin_client, note="x")
    db.expire_all()
    links = db.scalars(select(Delivery.link).where(Delivery.kind == "payment_details")).all()
    assert sorted(str(x) for x in links) == [PAGE, "None"]


def test_the_page_of_the_club_leads_to_the_details(admin_client: TestClient) -> None:
    assert f'href="{PAGE}"' in admin_client.get("/club/edit").text
    disable_module(admin_client, "membership")
    assert "data-payment-link" not in admin_client.get("/club/edit").text


STAFF_PAGE = "/membership/payment-details"
RIGHT = "membership.details"


def _coach_of(admin: TestClient, seed: Seed) -> tuple[str, str]:
    """Two member clubs, the coach works in the first one and has the right."""
    own, other = club(admin, "Свій", [seed.coach.id]), club(admin, "Сусідній")
    assert set_level(admin, seed, RIGHT, "write") == 204
    return own, other


def test_the_right_is_given_by_name_to_a_person_and_to_a_role(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    # Nobody has it by default, whatever the role in the club or the ready-made set.
    resource = resources.get(RIGHT)
    assert resource is not None
    for preset in (*BUILT_IN.values(), *PRESETS):
        assert level_for(preset, resource) == Level.NONE, preset.key
    assert coach_client.get(API).status_code == 403
    assert "Змінювати реквізити для оплати" in admin_client.get("/admin/permissions").text
    for level in ("read", "propose"):  # there is only yes and no
        assert set_level(admin_client, seed, RIGHT, level) == 422
    membership = db.get(UserClub, (seed.coach.id, seed.club.id))
    assert membership is not None
    membership.inherit_defaults = True  # the coaches of the tests do not follow their role
    db.commit()
    assert coach_client.get(API).status_code == 403
    path = f"/api/v1/admin/roles/coach/permissions/{RIGHT}"
    r = admin_client.put(
        "/api/v1/admin/roles/coach/permissions", json={"resource": RIGHT, "level": "write"}
    )
    assert r.status_code in (200, 204), r.text
    assert coach_client.get(API).status_code == 200
    assert admin_client.delete(path).status_code in (200, 204)
    assert coach_client.get(API).status_code == 403


def test_who_was_given_the_right_changes_the_own_club(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    own, other = _coach_of(admin_client, seed)
    # The way there: an entry of the menu, and the old address leads to it.
    assert f'href="{STAFF_PAGE}"' in coach_client.get("/").text
    r = coach_client.get(PAGE, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == STAFF_PAGE
    page = coach_client.get(STAFF_PAGE).text
    assert "data-pay-scope" in page and "Сусідній" not in page
    assert [x["member_club_id"] for x in coach_client.get(API).json()] == [own]
    token = {"csrf_token": coach_client.headers["X-CSRF-Token"]}
    r = coach_client.post(
        f"{STAFF_PAGE}?club={own}", data={**token, "card_number": CARD}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"] == f"{STAFF_PAGE}?club={own}"
    aid, parent = _parent(app, admin_client, "Свій", "sviy_c", own)
    assert _cards(parent, aid)["payment_details"]["card_number"] == CARD
    # The change log names the author; every administrator is told who and for which club.
    db.expire_all()
    entry = db.scalars(
        select(AuditLog).where(AuditLog.entity_type == "membership_payment_details")
    ).one()
    assert entry.actor_id == seed.coach.id and CARD in str(entry.changes)
    told = db.scalars(select(Delivery).where(Delivery.kind == "payment_details")).one()
    assert told.recipient_user_id == seed.admin.id
    assert "Coach" in told.body and "Свій" in told.body and CARD not in told.title + told.body
    # An administrator has the page among the settings, and only there.
    r = admin_client.get(f"{STAFF_PAGE}?club={other}", follow_redirects=False)
    assert r.headers["location"] == f"{PAGE}?club={other}"
    assert f'href="{STAFF_PAGE}"' not in admin_client.get("/").text


def test_not_another_member_club_and_not_the_common_set(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    own, other = _coach_of(admin_client, seed)
    _put(admin_client, note="Спільні")
    _put(admin_client, member_club_id=other, note="Чужі")
    token = {"csrf_token": coach_client.headers["X-CSRF-Token"]}
    _put(coach_client, 404, member_club_id=other, card_number=CARD)
    _put(coach_client, 403, card_number=CARD)
    r = coach_client.post(f"{STAFF_PAGE}?club={other}", data={**token, "note": "x"})
    assert r.status_code == 404
    for path in (STAFF_PAGE, PAGE):
        assert coach_client.post(path, data={**token, "note": "x"}).status_code == 403
    assert coach_client.get(f"{STAFF_PAGE}?club={other}").status_code == 404
    shown = coach_client.get(STAFF_PAGE).text
    assert "Чужі" not in shown and "Спільні" not in shown
    db.expire_all()
    assert set(db.scalars(select(PaymentDetails.note))) == {"Спільні", "Чужі"}
    # Whoever works in no member club has nothing to change, and is told why.
    db.execute(delete(member_club_coach).where(member_club_coach.c.member_club_id == own))
    db.commit()
    assert coach_client.get(API).json() == []
    assert "data-pay-no-club" in coach_client.get(STAFF_PAGE).text


def test_a_club_without_member_clubs_has_one_set_for_everybody_with_the_right(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    assert set_level(admin_client, seed, RIGHT, "write") == 204
    assert [x["member_club_id"] for x in coach_client.get(API).json()] == [None]
    _put(coach_client, card_number=CARD)
    assert admin_client.get(API).json()[0]["card_number"] == CARD


def test_a_right_taken_away_while_the_page_is_open(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    own, _other = _coach_of(admin_client, seed)
    page = coach_client.get(STAFF_PAGE).text
    version = re.search(r'name="version" value="([^"]*)"', page)
    assert version is not None
    form = {
        "csrf_token": coach_client.headers["X-CSRF-Token"],
        "version": version[1],
        "card_number": CARD,
    }
    assert set_level(admin_client, seed, RIGHT, "none") == 204
    assert coach_client.post(f"{STAFF_PAGE}?club={own}", data=form).status_code == 403
    _put(coach_client, 403, member_club_id=own, card_number=CARD)
    assert f'href="{STAFF_PAGE}"' not in coach_client.get("/").text
    db.expire_all()
    assert db.scalar(select(PaymentDetails)) is None


# ---- an administrator needs to be given it too -----------------------------------------------

ADMIN_RIGHT = "admin.payment_details"
ADMIN_RIGHTS_API = "/api/v1/admin/admin-rights"


def _give(admin: TestClient, user_id: str, level: str, right: str = ADMIN_RIGHT) -> None:
    r = admin.put(ADMIN_RIGHTS_API, json={"user_id": user_id, "right": right, "level": level})
    assert r.status_code == 200, r.text


def _deputy(app: FastAPI, db: Session, seed: Seed) -> tuple[str, TestClient]:
    user = add_user(db, seed.club, "admin2", "Second-Admin-2026", Role.ADMIN)
    db.commit()
    client = TestClient(app)
    web_login(client, "admin2", "Second-Admin-2026")
    return user.id, client


def test_an_administrator_has_it_only_when_it_was_given(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    me, deputy = _deputy(app, db, seed)
    token = {"csrf_token": deputy.headers["X-CSRF-Token"]}
    for path in (PAGE, STAFF_PAGE):
        assert deputy.get(path, follow_redirects=False).status_code == 403
        assert deputy.post(path, data={**token, "note": "x"}).status_code == 403
    assert deputy.get(API).status_code == 403
    _put(deputy, 403, note="x")
    # Nothing leads there either.
    for path in ("/", "/admin", "/membership", "/club/edit"):
        assert "payment-details" not in deputy.get(path).text, path
    # Not to be given to oneself.
    own = {"user_id": me, "right": ADMIN_RIGHT, "level": "write"}
    assert deputy.put(ADMIN_RIGHTS_API, json=own).status_code == 403
    assert db.scalar(select(PaymentDetails)) is None

    _give(admin_client, me, "write")
    assert deputy.get(PAGE).status_code == 200
    assert f'href="{PAGE}"' in deputy.get("/club/edit").text
    _put(deputy, card_number=CARD)
    # The super-administrator is told who did it.
    db.expire_all()
    told = db.scalars(select(Delivery).where(Delivery.kind == "payment_details")).one()
    assert told.recipient_user_id == seed.admin.id and "Автор зміни" in told.body
    # Taken away while the page is open.
    _give(admin_client, me, "none")
    assert deputy.post(PAGE, data={**token, "note": "x"}).status_code == 403


def test_who_does_not_have_it_does_not_give_it(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    me, deputy = _deputy(app, db, seed)
    _give(admin_client, me, "write", "admin.permissions")
    assert set_level(deputy, seed, "membership", "read") == 204  # the other rights are theirs
    roles = "/api/v1/admin/roles/coach/permissions"
    assert set_level(deputy, seed, RIGHT, "write") == 403
    r = deputy.put(roles, json={"resource": RIGHT, "level": "write"})
    assert r.status_code == 403
    assert coach_client.get(API).status_code == 403
    page = deputy.get(f"/admin/permissions?coach={seed.coach.id}").text
    row = page.split(f'data-coach-row="{RIGHT}"')[1].split("</li>")[0]
    assert "<select" not in row and "Ні" in row  # shown, not offered
    # Nor by going back to a role that has it, over a "no" somebody set for the person.
    membership = db.get(UserClub, (seed.coach.id, seed.club.id))
    assert membership is not None
    membership.inherit_defaults = True
    db.commit()
    assert admin_client.put(roles, json={"resource": RIGHT, "level": "write"}).status_code == 200
    assert set_level(admin_client, seed, RIGHT, "none") == 204
    reset = f"/api/v1/admin/permissions/{seed.coach.id}/reset"
    assert deputy.post(reset).status_code == 403
    assert coach_client.get(API).status_code == 403
    # With the right it is theirs to give.
    _give(admin_client, me, "write")
    assert set_level(deputy, seed, RIGHT, "write") == 204
    assert coach_client.get(API).status_code == 200


# ---- the member club goes and comes back -------------------------------------------------------


def test_the_set_goes_for_good_with_its_member_club(admin_client: TestClient, db: Session) -> None:
    south = club(admin_client, "Південь")
    _put(admin_client, note="Спільні")
    _put(admin_client, member_club_id=south, card_number=CARD)
    r = admin_client.post(f"/admin/member-clubs/{south}/delete", follow_redirects=False)
    assert r.status_code == 303
    assert admin_client.delete(f"/api/v1/admin/trash/member_club/{south}").status_code == 204
    db.expire_all()
    assert db.scalars(select(PaymentDetails.note)).all() == ["Спільні"]
    entries = db.scalars(
        select(AuditLog).where(AuditLog.entity_type == "membership_payment_details")
    ).all()
    gone = [e for e in entries if e.action == "purge"]
    # The entry of the removal names the field; the number is in the entry that set it.
    assert len(gone) == 1 and "card_number" in (gone[0].changes or {})["_private"]
    assert CARD not in str(gone[0].changes)
    assert any(CARD in str(e.changes) for e in entries if e.action == "create")


def test_the_administrators_are_told_when_the_club_goes_or_comes_back(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    second = add_user(db, seed.club, "admin2", "Second-Admin-2026", Role.ADMIN)
    db.commit()
    south, empty = club(admin_client, "Південь"), club(admin_client, "Порожній")
    _put(admin_client, member_club_id=south, card_number=CARD)

    def told() -> list[str]:
        db.expire_all()
        rows = db.scalars(select(Delivery).where(Delivery.kind == "payment_details")).all()
        assert {r.recipient_user_id for r in rows} == {second.id}
        return [r.body for r in rows]

    assert len(told()) == 1
    for id_ in (south, empty):  # the empty one changes nothing for its athletes
        admin_client.post(f"/admin/member-clubs/{id_}/delete")
    assert len(told()) == 2 and any("Клуб видалено" in b for b in told())
    for id_ in (south, empty):
        r = admin_client.post(f"/api/v1/admin/trash/member_club/{id_}/restore")
        assert r.status_code == 204
    assert len(told()) == 3 and any("Клуб відновлено" in b for b in told())
    assert all("Південь" in b and CARD not in b for b in told())


@pytest.mark.parametrize(
    ("owing", "named"),
    [
        ({"earlier"}, "earlier"),
        ({"oldest", "earlier"}, "oldest"),
        ({"earlier", "current"}, "current"),
        ({"earlier", "next"}, "earlier"),
        ({"next"}, "next"),
        (set(), "today"),
    ],
)
def test_the_purpose_names_the_membership_that_owes(
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    owing: set[str],
    named: str,
) -> None:
    aid = _athlete(admin_client, "Боржник", _born(10))
    _put(admin_client, card_number=CARD, purpose="{Місяць}")
    plan = MembershipPlan(club_id=seed.club.id, name="Місяць", price=Decimal("500"))
    db.add(plan)
    db.flush()
    starts = {
        "oldest": date(2026, 9, 15),
        "earlier": date(2026, 10, 15),
        "current": date(2026, 11, 15),
        "next": date(2027, 1, 15),
    }
    for key, start in starts.items():
        db.add(
            Membership(
                club_id=seed.club.id,
                athlete_id=aid,
                plan_id=plan.id,
                start_date=start,
                # The current one ends later than soon: a payment now is for this month.
                end_date=date(2027, 1, 14) if key == "current" else start + timedelta(days=30),
                price=Decimal("500") if key in owing else Decimal("0"),
            )
        )
    db.commit()
    today = date(2026, 12, 10)
    person = db.get(Athlete, aid)
    assert person is not None
    card = details_card(db, seed.club.id, person, today)
    assert card is not None
    month = {**starts, "today": today}[named]
    said = get_translator("uk").gettext(f"membership.pay.month.{month.month}")
    assert card["purpose"] == f"{said} {month.year}"
