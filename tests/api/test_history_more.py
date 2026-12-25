"""The athlete's history: a membership used up, the shop, the equipment, the private
trainings, who reads them, and «Back» that finds the same list. Invented people."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core import clock
from app.modules.attendance.models import AttendanceMark, AttendanceSession
from app.modules.equipment.models import EquipmentIssue, EquipmentItem
from app.modules.membership.models import Membership, MembershipPlan
from app.modules.private_training.models import PrivateTraining, PrivateTrainingAthlete
from app.modules.shop.models import ShopOrder
from tests.api.conftest_b import athlete, club, disable_module, set_level, without_ids
from tests.api.test_athlete_history import HX, _cabinet, made, texts, told
from tests.api.test_portal import _athlete
from tests.conftest import Seed


@pytest.fixture(autouse=True)
def today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clock, "_utcnow", lambda: datetime(2026, 3, 18, 10, tzinfo=UTC))


@pytest.fixture
def north(admin_client: TestClient, seed: Seed) -> str:
    return club(admin_client, "Північ", [seed.coach.id])


def _life(db: Session, seed: Seed, who: str, north: str) -> dict[str, Any]:
    base = {"club_id": seed.club.id}
    mine = {**base, "athlete_id": who}
    plan = MembershipPlan(**base, name="Два заняття", price=Decimal("300"), sessions_count=2)
    thing = EquipmentItem(**base, name="Рукавиці", size="12")
    lost = EquipmentItem(**base, name="Шолом", deleted_at=datetime(2026, 3, 1))
    held = {"starts_at": "10:00", "duration_min": 60, "note": "таємна нотатка"}
    private = PrivateTraining(
        **base, **held, coach_user_id=seed.coach.id, held_on=date(2026, 3, 11), status="held"
    )
    ahead = PrivateTraining(
        **base, **held, coach_user_id=seed.coach.id, held_on=date(2026, 3, 12), status="planned"
    )
    other = PrivateTraining(
        **base, **held, coach_user_id=seed.admin.id, held_on=date(2026, 3, 13), status="held"
    )
    days = [
        AttendanceSession(**base, member_club_id=north, held_on=date(2026, 2, d)) for d in (3, 5, 9)
    ]
    db.add_all([plan, thing, lost, private, ahead, other, *days])
    db.flush()
    pack = Membership(
        **mine,
        plan_id=plan.id,
        start_date=date(2026, 2, 1),
        end_date=date(2026, 3, 31),
        price=Decimal("300"),
        sessions_total=2,
        **made(date(2026, 2, 1)),
    )
    lent = {**mine, "due_on": date(2026, 4, 1), "deposit": Decimal("777"), "note": "таємна нотатка"}
    order = {**mine, "price": Decimal("1250"), **made(date(2026, 2, 20))}
    db.add_all(
        [
            pack,
            *(AttendanceMark(**mine, session_id=s.id, status="present") for s in days),
            *(PrivateTrainingAthlete(**mine, training_id=x.id) for x in (private, ahead, other)),
            EquipmentIssue(**lent, item_id=thing.id, issued_on=date(2026, 3, 2)),
            EquipmentIssue(
                **lent,
                item_id=lost.id,
                issued_on=date(2026, 1, 5),
                returned_on=date(2026, 1, 25),
            ),
            ShopOrder(
                **order,
                item_name="Кімоно",
                size="A2",
                quantity=2,
                status="issued",
                paid=True,
                paid_on=date(2026, 2, 21),
                paid_method="card",
                note="таємна нотатка",
            ),
            ShopOrder(
                **order,
                item_name="Повернене",
                status="cancelled",
                paid=True,
                paid_on=date(2026, 2, 22),
            ),
            ShopOrder(**order, item_name="Видалене", deleted_at=datetime(2026, 3, 1)),
        ]
    )
    db.commit()
    return {"thing": thing.id, "private": private.id}


def test_what_the_staff_reads(
    admin_client: TestClient, db: Session, seed: Seed, north: str
) -> None:
    a = athlete(admin_client, "Повний", north)
    ids = _life(db, seed, a, north)
    out = told(admin_client, a)
    lines = {(x["on"], x["kind"], x["text"], x["note"]) for x in out["lines"]}
    # The third training is over the number: the second one took the last.
    assert (
        "2026-02-05",
        "membership",
        "Використано всі тренування абонемента «Два заняття»",
        "Усього 2 тренування",
    ) in lines
    thing = "«Рукавиці», розмір 12"
    assert (
        "2026-03-02",
        "equipment",
        f"Видано спорядження {thing}",
        "Повернути до 01.04.2026",
    ) in lines
    assert ("2026-01-25", "equipment", "Повернено спорядження «Шолом»", "") in lines
    assert ("2026-01-05", "equipment", "Видано спорядження «Шолом»", "") in lines
    gi = "«Кімоно», розмір A2, 2 шт."
    assert ("2026-02-20", "shop", f"Замовлено в магазині: {gi}", "Видано") in lines
    (paid,) = [x for x in lines if x[3] == f"За товар {gi}"]
    assert (paid[0], paid[1]) == ("2026-02-21", "payment") and paid[2].endswith(", картка")
    assert paid[2].startswith("Оплата 2") and "500" in paid[2]
    assert [x[3] for x in lines if "Повернене" in x[2]] == ["Скасовано"]
    assert not [x for x in lines if "Повернене" in x[3]]  # the money went back
    private = [x for x in out["lines"] if x["kind"] == "training"]
    assert [x["on"] for x in private] == ["2026-03-13", "2026-03-11"]  # held ones only
    assert private[1]["href"] == f"/private-trainings/{ids['private']}"
    assert "таємна" not in str(out) and "777" not in without_ids(out) and "Видалене" not in str(out)
    hrefs = {x["href"] for x in out["lines"]} - {None}
    assert f"/equipment/items/{ids['thing']}" in hrefs
    for href in hrefs:
        assert admin_client.get(href).status_code == 200, href


def test_what_a_coach_reads(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed, north: str
) -> None:
    a = athlete(admin_client, "Правовий", north)
    _life(db, seed, a, north)
    body = {"user_id": seed.coach.id, "preset": "none"}
    assert admin_client.post("/api/v1/admin/permissions/preset", json=body).status_code == 200
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    assert told(coach_client, a)["kinds"] == ["club"]
    assert set_level(admin_client, seed, "equipment.issue", "read") == 204
    assert "equipment" not in told(coach_client, a)["kinds"]  # both rights, as on its pages
    assert set_level(admin_client, seed, "equipment.item", "read") == 204
    assert "equipment" in told(coach_client, a)["kinds"]
    assert set_level(admin_client, seed, "private_training", "read") == 204
    (mine,) = told(coach_client, a, kind="training")["lines"]  # not those of other coaches
    assert mine["on"] == "2026-03-11"
    assert "shop" not in told(coach_client, a)["kinds"]
    assert set_level(admin_client, seed, "shop.order", "read") == 204
    assert not {"shop", "payment"} & set(told(coach_client, a)["kinds"])  # both rights here too
    assert set_level(admin_client, seed, "shop.item", "read") == 204
    assert {"shop", "payment"} <= set(told(coach_client, a)["kinds"])
    disable_module(admin_client, "shop")
    # The day of a training is for those who read trainings.
    assert set_level(admin_client, seed, "membership", "read") == 204
    assert "Використано" not in str(told(coach_client, a))
    assert set_level(admin_client, seed, "attendance", "read") == 204
    assert "Використано" in str(told(coach_client, a))
    assert not {"shop", "payment"} & set(told(coach_client, a)["kinds"])


def test_the_cabinet_and_a_minor_whose_parents_pay(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, north: str
) -> None:
    a = _athlete(admin_client, "Підліток", date(2010, 1, 1), north)
    _life(db, seed, a, north)
    parent = _cabinet(app, admin_client, a, "parent", "parent")
    out = told(parent, a, mine=True)
    assert {"payment", "membership", "training", "equipment", "shop"} <= set(out["kinds"])
    assert "777" not in " ".join(texts(out)) and "таємна" not in str(out)
    hrefs = {x["href"] for x in out["lines"]} - {None}
    assert hrefs == {"/my/shop/orders"}
    assert parent.get("/my/shop/orders").status_code == 200
    teen = _cabinet(app, admin_client, a, "self", "teen")
    # The teen's own account reads of the shop what it asked for itself, and no money.
    db.add(
        ShopOrder(
            club_id=seed.club.id,
            athlete_id=a,
            item_name="Пояс",
            price=Decimal("640"),
            paid=True,
            paid_on=date(2026, 3, 15),
            created_by=teen.get("/api/v1/auth/me").json()["id"],
            **made(date(2026, 3, 14)),
        )
    )
    db.commit()
    seen = told(teen, a, mine=True)
    assert seen["parents_pay"] and "payment" not in seen["kinds"]
    assert [x for x in texts(seen) if "магазині" in x] == ["Замовлено в магазині: «Пояс»"]
    # Only what a person reads: addresses, ids and the QR code hold any digits by chance.
    page = teen.get(f"/my/history?a={a}").text
    main = page[page.index("<main") : page.index("</main>")]
    read = " ".join(re.sub(r"<[^>]*>", " ", main).split())
    assert "«Пояс»" in read
    for money in ("640", "1250", "1 250", "2500", "2 500", "777"):
        assert money not in read and money not in " ".join(texts(seen))
    disable_module(admin_client, "equipment", "athlete")
    assert "equipment" not in told(parent, a, mine=True)["kinds"]


def _replaced(client: TestClient, url: str, page: str, **q: str) -> str | None:
    r = client.get(url, params=q, headers={**HX, "HX-Current-URL": page})
    assert r.status_code == 200
    return r.headers.get("HX-Replace-Url")


def test_back_finds_the_same_list(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, north: str
) -> None:
    a = _athlete(admin_client, "Дорослий", date(2000, 1, 1), north)
    _life(db, seed, a, north)
    piece, profile = f"/athletes/{a}/history", f"/athletes/{a}"
    at = f"http://testserver{profile}?tab=history&kind=shop#x"
    assert _replaced(admin_client, piece, at, kind="equipment") == (
        f"{profile}?tab=history&kind=equipment"
    )
    assert _replaced(admin_client, piece, at, kind="") == f"{profile}?tab=history"
    assert _replaced(admin_client, piece, at, n="40") == f"{profile}?tab=history&n=40"
    # Opened on another tab, then switched to the history.
    sport = f"http://testserver{profile}?tab=sport#weight"
    assert _replaced(admin_client, piece, sport, kind="shop") == f"{profile}?tab=history&kind=shop"
    # A kind the athlete has nothing of is not kept, and no other page gets an address.
    assert _replaced(admin_client, piece, at, kind="<b>") == f"{profile}?tab=history"
    assert _replaced(admin_client, piece, "http://testserver/athletes", kind="shop") is None
    page = admin_client.get(f"{profile}?tab=history&kind=equipment").text
    assert 'data-events="equipment"' in page and 'data-event="shop"' not in page
    assert 'data-events=""' in admin_client.get(f"{profile}?kind=nothing").text
    c = _cabinet(app, admin_client, a, "self", "grown")
    mine = f"/my/history?a={a}"
    assert _replaced(c, mine, f"http://testserver{mine}", kind="shop") == f"{mine}&kind=shop"
