"""What the trash must not remove for good, and what it must announce first.

* An athlete with money on the card (memberships and payments, a paid federation fee, a
  thing of the club or its deposit, an order that is not finished or not paid) stays, by
  the same ``retention.keep`` providers that hold «Особисті дані»: for the daily job,
  «Видалити назавжди», «Очистити все» and the profile alike. The page says why, the notice
  does not count the card, the job counts it as kept and goes on with the others.
* A record that becomes removable without a notice having told about it starts the hold of
  seven days and a new notice: a kind whose function was off for the club, a kind that got
  a purge, a card that is kept no longer.

The kinds are the real ones of the modules (``tests/api/test_trash_retention.py`` keeps
to two).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import trash
from app.core.config import Settings
from app.core.events.bus import bus
from app.core.models import AuditLog, ModuleSetting
from app.core.modules.registry import registry
from app.core.trash import TRASH_EXTENSION_POINT, TrashPurgeSoon
from app.modules.competitions.models import Tournament
from app.modules.equipment.models import EquipmentIssue, EquipmentItem
from app.modules.membership.models import Membership, MembershipPlan, Payment
from app.modules.shop.models import ShopOrder
from app.modules.sport.models import Federation, FederationMembership
from app.modules.trials.models import Trial
from tests.api.conftest_b import athlete
from tests.api.test_competitions import _tournament
from tests.api.test_trash_retention import (
    _ago,
    _announced,
    _backdate,
    _exists,
    _items,
    _job,
    _on_day,
    _purge_all,
    _settle,
)
from tests.conftest import Seed, club_day, page_csrf

TRASH = "/api/v1/admin/trash"
MONEY = "membership.retention.keep"


@pytest.fixture(autouse=True)
def scheduled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trash, "job_scheduled", lambda: True)


@pytest.fixture(autouse=True)
def receiver(app: object) -> Iterator[list[TrashPurgeSoon]]:
    """What the notices said. After ``app``: the application subscribes its modules anew."""
    handlers = bus._handlers
    before = {etype: list(found) for etype, found in handlers.items()}
    received: list[TrashPurgeSoon] = []
    bus.subscribe(TrashPurgeSoon, received.append)
    yield received
    handlers.clear()
    handlers.update(before)


@pytest.fixture(autouse=True)
def settled(db: Session, seed: Seed) -> None:
    _settle(db, seed.club.id)


def _deleted(client: TestClient, db: Session, last: str, days_ago: int) -> str:
    athlete_id = athlete(client, last, None)
    return _delete(client, db, athlete_id, days_ago)


def _delete(client: TestClient, db: Session, athlete_id: str, days_ago: int) -> str:
    assert client.delete(f"/api/v1/athletes/{athlete_id}").status_code == 204
    _backdate(db, athlete_id, days_ago)
    return athlete_id


def _paid(db: Session, club: str, athlete_id: str) -> None:
    """A membership of long ago with its payment."""
    plan = MembershipPlan(club_id=club, name="Month", price=500)
    db.add(plan)
    db.flush()
    start = club_day() - timedelta(days=200)
    m = Membership(
        plan_id=plan.id,
        club_id=club,
        athlete_id=athlete_id,
        start_date=start,
        end_date=start + timedelta(days=30),
        price=500,
    )
    db.add(m)
    db.flush()
    db.add(
        Payment(
            club_id=club,
            membership_id=m.id,
            athlete_id=athlete_id,
            paid_on=start,
            amount=Decimal("500"),
        )
    )
    db.commit()


def _fee(db: Session, club: str, athlete_id: str) -> None:
    federation = Federation(club_id=club, name="Federation", short_name="F")
    db.add(federation)
    db.flush()
    db.add(
        FederationMembership(
            club_id=club,
            athlete_id=athlete_id,
            federation_id=federation.id,
            season=2025,
            fee_paid=True,
            fee_amount=Decimal("300"),
        )
    )
    db.commit()


def _thing(db: Session, club: str, athlete_id: str, *, returned: bool, deposit: bool) -> None:
    item = EquipmentItem(club_id=club, name="Kimono")
    db.add(item)
    db.flush()
    day = club_day() - timedelta(days=150)
    db.add(
        EquipmentIssue(
            club_id=club,
            item_id=item.id,
            athlete_id=athlete_id,
            issued_on=day,
            due_on=day + timedelta(days=30),
            deposit=Decimal("500") if deposit else None,
            returned_on=day + timedelta(days=20) if returned else None,
        )
    )
    db.commit()


def _order(db: Session, club: str, athlete_id: str, status: str, paid: bool) -> str:
    order = ShopOrder(
        club_id=club,
        item_name="Kimono",
        athlete_id=athlete_id,
        quantity=1,
        price=Decimal("1200"),
        status=status,
        paid=paid,
    )
    db.add(order)
    db.commit()
    return str(order.id)


def _sum(db: Session, club: str) -> Any:
    db.expire_all()
    return db.scalar(select(func.sum(Payment.amount)).where(Payment.club_id == club))


def _marks(db: Session) -> list[AuditLog]:
    db.expire_all()
    stmt = select(AuditLog).where(
        AuditLog.action == trash.AUDIT_HOLD, AuditLog.entity_type == trash.AUDIT_ENTITY
    )
    return list(db.scalars(stmt.order_by(AuditLog.created_at, AuditLog.id)))


# ---- a card with money stays ----------------------------------------------------------------


def test_the_job_keeps_a_card_with_payments_and_removes_the_others(
    admin_client: TestClient, db: Session, settings: Settings, seed: Seed
) -> None:
    club = seed.club.id
    payer = athlete(admin_client, "Платник", None)
    _paid(db, club, payer)
    order = _order(db, club, payer, "issued", False)  # given out and never paid: a debt
    _delete(admin_client, db, payer, 91)
    plain = _deleted(admin_client, db, "Звичайний", 91)
    _announced(db, club)

    # The page: why it stays, instead of the day it goes.
    items = _items(admin_client)
    kept = items[payer]
    assert (kept["purgeable"], kept["purge_on"], kept["days_left"]) == (False, None, None)
    assert "абонементи або оплати" in kept["purge_refusal"]
    assert (items[plain]["purgeable"], items[plain]["days_left"]) == (True, 0)
    html = admin_client.get("/admin/trash").text
    assert "абонементи або оплати" in html and "data-trash-refusal" in html

    report = _job(db, settings)[club]
    assert (report.counts, report.kept, report.failed) == ({"athlete": 1}, 1, 0)
    assert _exists(db, payer) and not _exists(db, plain)
    assert _sum(db, club) == 500
    assert db.scalar(select(func.count()).select_from(Membership)) == 1
    debt = db.get(ShopOrder, order)
    assert debt is not None and debt.athlete_id == payer
    # The next day it is kept again, without an entry a day in the change log.
    before = db.scalar(select(func.count()).select_from(AuditLog))
    report = _job(db, settings)[club]
    assert (report.total, report.kept) == (0, 1)
    assert db.scalar(select(func.count()).select_from(AuditLog)) == before


def test_by_hand_the_card_is_refused_with_the_reason(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    club = seed.club.id
    payer = athlete(admin_client, "Платник", None)
    _paid(db, club, payer)
    _delete(admin_client, db, payer, 5)
    plain = _deleted(admin_client, db, "Звичайний", 5)

    r = admin_client.delete(f"{TRASH}/athlete/{payer}")
    assert r.status_code == 422 and r.json()["detail"]["errors"] == {"_": MONEY}
    # «Очистити все» counts what really goes, and says that something stays.
    page = admin_client.get("/admin/trash").text
    assert "Буде видалено назавжди 1 запис" in page and "залишаться" in page
    r = _purge_all(admin_client)
    assert r.status_code == 200, r.text
    assert (r.json()["purged"], r.json()["kept"], r.json()["failed"]) == ({"athlete": 1}, 1, 0)
    assert _exists(db, payer) and not _exists(db, plain)
    assert _sum(db, club) == 500

    # The profile of the deleted athlete: the reason instead of the form, and the same
    # refusal for a request sent past the page.
    profile = admin_client.get(f"/athletes/{payer}")
    assert "data-purge-refusal" in profile.text and "абонементи або оплати" in profile.text
    assert f'action="/athletes/{payer}/purge"' not in profile.text
    r = admin_client.post(
        f"/athletes/{payer}/purge",
        data={
            "confirm_name": "Платник",
            "csrf_token": page_csrf(admin_client, f"/athletes/{payer}"),
        },
        follow_redirects=False,
    )
    assert r.status_code in (302, 303)
    assert _exists(db, payer) and _sum(db, club) == 500


@pytest.mark.parametrize(
    ("what", "reason"),
    [
        ("fee", "sport.retention.keep"),
        ("thing", "equipment.retention.keep"),
        ("deposit", "equipment.retention.keep"),
        ("debt", "shop.retention.keep"),
        ("open order", "shop.retention.keep"),
        ("membership in the trash", MONEY),
    ],
)
def test_every_kind_of_money_keeps_the_card(
    admin_client: TestClient, db: Session, settings: Settings, seed: Seed, what: str, reason: str
) -> None:
    club = seed.club.id
    a = athlete(admin_client, "Винний", None)
    if what == "fee":
        _fee(db, club, a)
    elif what == "thing":
        _thing(db, club, a, returned=False, deposit=False)
    elif what == "deposit":
        _thing(db, club, a, returned=True, deposit=True)
    elif what == "debt":
        _order(db, club, a, "issued", False)
    elif what == "open order":
        _order(db, club, a, "new", True)
    else:
        _paid(db, club, a)
        for m in db.scalars(select(Membership)):
            m.deleted_at = _ago(100)
        db.commit()
    _delete(admin_client, db, a, 91)
    _announced(db, club)
    r = admin_client.delete(f"{TRASH}/athlete/{a}")
    assert r.status_code == 422, r.text
    if what != "thing":  # a thing that is out is named by the equipment itself
        assert r.json()["detail"]["errors"] == {"_": reason}
    assert _items(admin_client)[a]["purgeable"] is False
    report = _job(db, settings)[club]
    # The membership in the trash still has its payment: it stays too, by its own rule.
    kept = 2 if what == "membership in the trash" else 1
    assert (report.total, report.kept, report.failed) == (0, kept, 0)
    assert _exists(db, a)


def test_what_is_settled_or_only_about_the_cards_period_does_not_keep_it(
    admin_client: TestClient, db: Session, settings: Settings, seed: Seed
) -> None:
    """A paid order that was given out stays in the shop without the card; a trial of
    not long ago keeps a card on «Особисті дані», not one somebody deleted by hand."""
    club = seed.club.id
    a = athlete(admin_client, "Розрахований", None)
    order = _order(db, club, a, "issued", True)
    _thing(db, club, a, returned=True, deposit=False)
    db.add(Trial(club_id=club, athlete_id=a, status="declined", first_contact_on=club_day()))
    db.commit()
    _delete(admin_client, db, a, 91)
    _announced(db, club)
    assert _items(admin_client)[a]["purgeable"] is True
    assert _job(db, settings)[club].counts == {"athlete": 1}
    kept = db.get(ShopOrder, order)
    assert kept is not None and kept.athlete_id is None and kept.paid is True


def test_the_notice_does_not_count_a_card_that_stays(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    receiver: list[TrashPurgeSoon],
) -> None:
    payer = athlete(admin_client, "Платник", None)
    _paid(db, seed.club.id, payer)
    _delete(admin_client, db, payer, 83)
    _deleted(admin_client, db, "Звичайний", 83)
    _job(db, settings)
    assert [e.count for e in receiver] == [1]


def test_a_card_that_alone_is_due_and_stays_brings_no_notice_and_no_hold(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    receiver: list[TrashPurgeSoon],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its day has come and nobody was told: that is no missed notice, it does not go."""
    payer = athlete(admin_client, "Платник", None)
    _paid(db, seed.club.id, payer)
    _delete(admin_client, db, payer, 120)
    holds = len(_marks(db))
    for day in range(3):
        _on_day(monkeypatch, day)
        assert _job(db, settings)[seed.club.id].kept == 1
    assert receiver == []
    marks = _marks(db)
    # One mark more: what the job knows now (the kinds, the kept card), the same hold.
    assert len(marks) == holds + 1 and marks[-1].entity_id == marks[0].entity_id
    assert marks[-1].changes[trash.MARK_KEPT] == [f"athlete:{payer}"]


# ---- what becomes removable is announced first ------------------------------------------------


def test_a_card_that_is_kept_no_longer_is_announced_and_waits_a_week(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    receiver: list[TrashPurgeSoon],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The debt of a deleted athlete is paid months later: the card's day came long ago,
    and no notice ever counted it."""
    club = seed.club.id
    debtor = athlete(admin_client, "Боржник", None)
    order = _order(db, club, debtor, "issued", False)
    _delete(admin_client, db, debtor, 120)
    _announced(db, club)
    assert _job(db, settings)[club].kept == 1
    assert receiver == []

    _on_day(monkeypatch, 1)
    row = db.get(ShopOrder, order)
    assert row is not None
    row.paid = True
    db.commit()
    assert _items(admin_client)[debtor]["days_left"] == 7  # the page, before the job comes
    report = _job(db, settings)[club]
    assert (report.total, report.kept) == (0, 0) and _exists(db, debtor)
    assert [e.count for e in receiver] == [1]
    assert _marks(db)[-1].entity_id == (club_day() + timedelta(days=1)).isoformat()
    for day in range(2, 8):
        _on_day(monkeypatch, day)
        assert _job(db, settings)[club].total == 0
    _on_day(monkeypatch, 8)
    assert _job(db, settings)[club].counts == {"athlete": 1}
    assert len(receiver) == 1


def test_a_record_of_a_function_that_was_off_is_announced_when_it_is_switched_on(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    receiver: list[TrashPurgeSoon],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    club = seed.club.id
    t = _tournament(admin_client)
    assert admin_client.delete(f"/api/v1/tournaments/{t['id']}").status_code == 204
    row = db.get(Tournament, t["id"])
    assert row is not None
    row.deleted_at = _ago(100)  # its day came ten days ago, but the function is off
    db.add(ModuleSetting(club_id=club, module="competitions", role="*", enabled=False))
    db.commit()
    _deleted(admin_client, db, "Оголошений", 83)

    _job(db, settings)  # day 0: the notice is about the athlete alone
    assert [e.count for e in receiver] == [1]
    for day in range(1, 5):
        _on_day(monkeypatch, day)
        _job(db, settings)

    setting = db.scalars(select(ModuleSetting).where(ModuleSetting.module == "competitions")).one()
    setting.enabled = True
    db.commit()
    _on_day(monkeypatch, 5)
    item = _items(admin_client)[t["id"]]
    assert item["days_left"] == 7  # not «найближчим часом»
    assert _job(db, settings)[club].total == 0
    db.expire_all()
    assert db.get(Tournament, t["id"]) is not None
    assert [e.count for e in receiver] == [1, 2]  # told again, with the tournament
    assert _marks(db)[-1].entity_id == (club_day() + timedelta(days=5)).isoformat()
    for day in range(6, 12):
        _on_day(monkeypatch, day)
        assert _job(db, settings)[club].total == 0
    _on_day(monkeypatch, 12)
    assert _job(db, settings)[club].counts == {"athlete": 1, "tournament": 1}


def test_a_kind_that_gets_a_purge_is_announced_first(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    receiver: list[TrashPurgeSoon],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A later version gives a purge to a kind that had none."""
    club = seed.club.id
    kinds = next(
        spec.extensions[TRASH_EXTENSION_POINT]
        for spec in registry.all()
        if any(k.key == "tournament" for k in spec.extensions.get(TRASH_EXTENSION_POINT, []))
    )
    saved = list(kinds)
    kinds[:] = [replace(k, purge=None) if k.key == "tournament" else k for k in saved]
    try:
        t = _tournament(admin_client)
        assert admin_client.delete(f"/api/v1/tournaments/{t['id']}").status_code == 204
        row = db.get(Tournament, t["id"])
        assert row is not None
        row.deleted_at = _ago(100)
        db.commit()
        _announced(db, club)
        assert _job(db, settings)[club].total == 0
        assert _items(admin_client)[t["id"]]["purge_on"] is None
    finally:
        kinds[:] = saved
    _on_day(monkeypatch, 1)
    assert _items(admin_client)[t["id"]]["days_left"] == 7
    assert _job(db, settings)[club].total == 0
    assert [e.count for e in receiver] == [1]
    for day in range(2, 8):
        _on_day(monkeypatch, day)
        assert _job(db, settings)[club].total == 0
    _on_day(monkeypatch, 8)
    assert _job(db, settings)[club].counts == {"tournament": 1}


def test_a_mark_of_the_version_before_is_brought_up_to_date_without_a_hold(
    admin_client: TestClient, db: Session, settings: Settings, seed: Seed
) -> None:
    """The first run after the update: the kinds of today are written down, and what was
    announced under the old version goes on its day."""
    club = seed.club.id
    assert trash.MARK_KINDS not in (_marks(db)[-1].changes or {})
    due = _deleted(admin_client, db, "Давній", 91)
    _announced(db, club)
    assert _job(db, settings)[club].counts == {"athlete": 1}
    assert not _exists(db, due)
    marks = _marks(db)
    assert len(marks) == 2 and marks[1].entity_id == marks[0].entity_id
    assert "athlete" in marks[1].changes[trash.MARK_KINDS]
    _job(db, settings)
    assert len(_marks(db)) == 2  # written once


def test_a_function_switched_off_and_on_again_is_a_new_kind(
    admin_client: TestClient, db: Session, settings: Settings, seed: Seed
) -> None:
    club = seed.club.id
    _job(db, settings)
    assert "tournament" in _marks(db)[-1].changes[trash.MARK_KINDS]
    off = ModuleSetting(club_id=club, module="competitions", role="*", enabled=False)
    db.add(off)
    db.commit()
    _job(db, settings)
    assert "tournament" not in _marks(db)[-1].changes[trash.MARK_KINDS]
    began = _marks(db)[-1].entity_id
    off.enabled = True
    db.commit()
    _job(db, settings)
    assert _marks(db)[-1].entity_id == club_day().isoformat() != began


# ---- a deleted membership with payments -------------------------------------------------------

PAID = "membership.trash.has_payments"


def _membership_in_the_trash(db: Session, days_ago: int, *, payments_too: bool) -> str:
    """As before the update, when a membership could be deleted with its payments on it."""
    m = db.scalars(select(Membership)).one()
    m.deleted_at = _ago(days_ago)
    if payments_too:
        for p in m.payments:
            p.deleted_at = _ago(days_ago)
    db.commit()
    return str(m.id)


def test_a_deleted_membership_with_payments_stays_and_can_be_restored(
    admin_client: TestClient, db: Session, settings: Settings, seed: Seed
) -> None:
    club = seed.club.id
    a = athlete(admin_client, "Платник", None)
    _paid(db, club, a)
    m = _membership_in_the_trash(db, 100, payments_too=False)
    _announced(db, club)

    item = _items(admin_client)[m]
    assert (item["purgeable"], item["purge_on"], item["days_left"]) == (False, None, None)
    assert "записано оплати" in item["purge_refusal"] and "відновіть" in item["purge_refusal"]
    r = admin_client.delete(f"{TRASH}/membership/{m}")
    assert r.status_code == 422 and r.json()["detail"]["errors"] == {"_": PAID}
    r = _purge_all(admin_client)
    assert r.status_code == 200 and (r.json()["purged"], r.json()["kept"]) == ({}, 1)
    report = _job(db, settings)[club]
    assert (report.total, report.kept, report.failed) == (0, 1, 0)
    assert _sum(db, club) == 500
    assert db.scalar(select(func.count()).select_from(Membership)) == 1

    # The athlete got another membership for the same days meanwhile: the restore is not
    # asked about it and not refused.
    old = db.get_one(Membership, m)
    db.add(
        Membership(
            plan_id=old.plan_id,
            club_id=club,
            athlete_id=a,
            start_date=old.start_date,
            end_date=old.end_date,
            price=500,
        )
    )
    db.commit()
    r = admin_client.post(f"{TRASH}/membership/{m}/restore")
    assert r.status_code == 204, r.text
    db.expire_all()
    assert db.get_one(Membership, m).deleted_at is None
    assert m not in _items(admin_client)


def test_a_membership_without_live_payments_goes_and_the_card_after_its_week(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    receiver: list[TrashPurgeSoon],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The payments were deleted on purpose: no money is left, the membership goes with
    them, and then nothing holds the card. No notice ever counted it, so it gets one."""
    club = seed.club.id
    a = athlete(admin_client, "Колишній", None)
    _paid(db, club, a)
    m = _membership_in_the_trash(db, 100, payments_too=True)
    _delete(admin_client, db, a, 120)
    _announced(db, club)
    assert _items(admin_client)[m]["purgeable"] is True
    assert _items(admin_client)[a]["purgeable"] is False

    report = _job(db, settings)[club]
    assert (report.counts, report.kept, report.failed) == ({"membership": 1}, 1, 0)
    db.expire_all()
    assert db.get(Membership, m) is None and _sum(db, club) is None and _exists(db, a)
    assert receiver == []

    _on_day(monkeypatch, 1)
    assert _items(admin_client)[a]["days_left"] == 7
    report = _job(db, settings)[club]
    assert (report.total, report.kept) == (0, 0) and _exists(db, a)
    assert [e.count for e in receiver] == [1]
    _on_day(monkeypatch, 8)
    assert _job(db, settings)[club].counts == {"athlete": 1}


def test_the_question_says_what_goes_with_the_card_and_what_does_not(
    admin_client: TestClient, db: Session
) -> None:
    gone = _deleted(admin_client, db, "Звичайний", 5)
    said = [
        _items(admin_client)[gone]["purge_note"],
        admin_client.get("/admin/trash").text,
        admin_client.get(f"/athletes/{gone}").text,
    ]
    for text in said:
        for words in ("відвідування", "результати змагань", "розряди та звання"):
            assert words in text
        # The account of the cabinet stays, and the question says so.
        assert "Обліковий запис кабінету спортсмена або батьків при цьому не видаляється" in text
