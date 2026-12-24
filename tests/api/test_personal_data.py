"""Warnings about unusually many opened or exported cards, and the records past their
period: what is counted, what is never stored, who may look, what is never removed."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.core import watch
from app.core.audit.service import bind_actor
from app.core.config import Settings
from app.core.context import Actor
from app.core.db import utcnow
from app.core.models import AccessTally, AuditLog, Club, LoginAttempt, UserSession
from app.core.retention import months_before
from app.modules.athletes.models import Athlete
from app.modules.insurance.models import InsurancePolicy
from app.modules.medical.models import MedicalCertificate
from app.modules.membership.models import Membership, MembershipPlan
from app.modules.shop.models import ShopOrder
from app.modules.trials.models import Trial
from tests.api.test_admin import set_level
from tests.api.test_backup_api import club_admin_client  # noqa: F401 - a fixture
from tests.api.test_member_clubs import _club
from tests.conftest import ADMIN_PASSWORD, Seed, club_day, page_csrf

API = "/api/v1/admin/personal-data"
PAGE = "/admin/personal-data"
TODAY = club_day()
LONG_AGO = datetime(2015, 1, 10, 12, tzinfo=UTC)


@pytest.fixture(autouse=True)
def fresh_memory() -> Iterator[None]:
    watch.forget_opened()
    yield
    watch.forget_opened()


def person(db: Session, club: Club, name: str, *, left: bool = False) -> Athlete:
    a = Athlete(
        club_id=club.id,
        first_name="Test",
        last_name=name,
        birth_date=date(2010, 5, 5),
        status="left" if left else "active",
        sort_name=name.casefold(),
        search_text=name.casefold(),
    )
    db.add(a)
    db.commit()
    if left:
        db.execute(update(Athlete).where(Athlete.id == a.id).values(updated_at=LONG_AGO))
        db.commit()
    return a


def other_club(db: Session) -> Club:
    club = Club(name="Other", slug="other")
    db.add(club)
    db.commit()
    return club


def tally(db: Session) -> list[tuple[int, int]]:
    db.expire_all()
    rows = db.scalars(select(AccessTally).order_by(AccessTally.hour)).all()
    return [(r.cards, r.records) for r in rows]


def put(db: Session, seed: Seed, *, hours_ago: int = 0, cards: int = 0, records: int = 0) -> None:
    now = utcnow().replace(minute=0, second=0, microsecond=0)
    db.add(
        AccessTally(
            club_id=seed.club.id,
            user_id=seed.coach.id,
            hour=now - timedelta(hours=hours_ago),
            cards=cards,
            records=records,
        )
    )
    db.commit()


# ---- counting ---------------------------------------------------------------------------------


def test_cards_are_counted_once_an_hour_and_nobody_is_named(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    one, two = person(db, seed.club, "Alpha"), person(db, seed.club, "Beta")
    for url in (f"/athletes/{one.id}", f"/athletes/{one.id}?tab=health", f"/athletes/{two.id}"):
        assert admin_client.get(url).status_code == 200
    assert admin_client.get(f"/api/v1/athletes/{one.id}").status_code == 200
    assert [c for c, _r in tally(db)] in ([2], [2, 0], [1, 1], [1, 2])  # an hour may turn
    row = db.scalars(select(AccessTally)).first()
    assert row is not None
    assert set(AccessTally.__table__.columns.keys()) == {
        "id", "club_id", "user_id", "hour", "cards", "records", "told_at",
    }  # fmt: skip


def test_exports_are_counted_by_people(admin_client: TestClient, db: Session, seed: Seed) -> None:
    people = [person(db, seed.club, f"N{i}") for i in range(3)]
    assert admin_client.get("/athletes/export.csv").status_code == 200
    ids = ",".join(a.id for a in people[:2])
    assert admin_client.get(f"/athletes/sheets?ids={ids}").status_code == 200
    assert admin_client.get(f"/athletes/{people[0].id}/consent-form").status_code == 200
    assert sum(r for _c, r in tally(db)) == 6
    said = db.scalars(select(AuditLog.summary).where(AuditLog.action == "export")).all()
    assert "consent form" in said
    assert not any("N0" in (s or "") for s in said)


def test_a_failed_count_never_breaks_the_page(
    admin_client: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = person(db, seed.club, "Alpha")

    def broken(*_a: object, **_k: object) -> None:
        raise RuntimeError("no counting today")

    monkeypatch.setattr(watch, "_add", broken)
    assert admin_client.get(f"/athletes/{a.id}").status_code == 200


def test_a_failed_count_never_breaks_an_export(
    admin_client: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    person(db, seed.club, "Alpha")

    def broken(session: Session, *_a: object, **_k: object) -> None:
        session.execute(text("SELECT no_such_column FROM club"))

    monkeypatch.setattr(watch, "_add", broken)
    r = admin_client.get("/athletes/export.csv")
    assert r.status_code == 200 and "Alpha" in r.text
    db.expire_all()
    assert db.scalars(select(AuditLog).where(AuditLog.action == "export")).one()


def test_an_ordinary_use_of_the_list_by_a_coach_is_not_counted(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    home = _club(admin_client, "Home", [seed.coach.id])
    for i in range(3):
        person(db, seed.club, f"N{i}").member_club_id = home
    db.commit()
    set_level(admin_client, seed, "athlete.core", "read")
    for _again in range(3):
        assert "N0" in coach_client.get("/athletes").text
    assert len(coach_client.get("/api/v1/athletes").json()["items"]) == 3
    assert tally(db) == []  # no contacts in the answer: the same as the web list
    set_level(admin_client, seed, "athlete.contacts", "read")
    assert "N0" in coach_client.get("/athletes").text
    assert tally(db) == []
    assert len(coach_client.get("/api/v1/athletes").json()["items"]) == 3
    assert tally(db) == [(3, 0)]  # three full cards in one answer
    assert admin_client.get(API).json()["alerts"] == []


def test_the_whole_list_through_the_api_is_told(
    admin_client: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = utcnow()
    monkeypatch.setattr(watch, "utcnow", lambda: now)  # both pages within one hour
    for i in range(22):
        person(db, seed.club, f"N{i}")
    admin_client.put(f"{API}/settings", json={"limits": {"cards": 20}})
    for page in (1, 2):
        assert admin_client.get(f"/api/v1/athletes?size=11&page={page}").status_code == 200
    assert [a["count"] for a in admin_client.get(API).json()["alerts"]] == [22]


@pytest.mark.parametrize(("columns", "counted"), [(["name"], 0), (["name", "phone"], 2)])
def test_a_report_counts_when_it_shows_contacts(
    admin_client: TestClient, db: Session, seed: Seed, columns: list[str], counted: int
) -> None:
    for i in range(2):
        person(db, seed.club, f"N{i}")
    body = {"dataset": "athletes", "columns": columns}
    assert admin_client.post("/api/v1/reports/run", json=body).status_code == 200
    assert sum(c for c, _r in tally(db)) == counted


@pytest.mark.parametrize("part", ["edit", "quick"])
def test_the_edit_page_and_the_window_with_the_phones_are_a_card_too(
    admin_client: TestClient, db: Session, seed: Seed, part: str
) -> None:
    a = person(db, seed.club, "Alpha")
    r = admin_client.get(f"/athletes/{a.id}/{part}", headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert tally(db) == [(1, 0)]


def test_what_was_typed_into_the_trial_form_counts(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    typed = [{"phone": "+380000000000"}, {"similar_athlete_id": "x"}, None]
    for i, data in enumerate(typed):
        db.add(
            Trial(
                club_id=seed.club.id,
                athlete_id=person(db, seed.club, f"N{i}").id,
                status="requested",
                first_contact_on=TODAY,
                request_data=data,
            )
        )
    db.commit()
    assert len(admin_client.get("/api/v1/trials").json()) == 3
    assert sum(c for c, _r in tally(db)) == 1


# ---- the notice -------------------------------------------------------------------------------


def test_an_ordinary_evening_is_quiet(admin_client: TestClient, db: Session, seed: Seed) -> None:
    for hour in range(4):  # four groups one after another, every card opened, a list saved
        put(db, seed, hours_ago=hour, cards=40, records=40)
    assert admin_client.get(API).json()["alerts"] == []


def test_too_many_cards_and_records_are_told(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    put(db, seed, cards=101)
    for hour in (1, 2, 3):
        put(db, seed, hours_ago=hour, records=101)
    found = admin_client.get(API).json()["alerts"]
    assert {a["kind"] for a in found} == {"cards", "records"}
    assert {a["name"] for a in found} == {"Coach"}
    assert 303 in {a["count"] for a in found} or len(found) > 2  # a midnight in between
    page = admin_client.get(PAGE).text
    assert 'data-watch-alert="cards"' in page
    assert f'href="{PAGE}"' in admin_client.get("/attention").text
    # The limits are the club's.
    r = admin_client.put(f"{API}/settings", json={"limits": {"cards": 200, "records": 1000}})
    assert r.status_code == 200 and r.json()["alerts"] == []


def test_records_far_apart_do_not_add_up(admin_client: TestClient, db: Session, seed: Seed) -> None:
    put(db, seed, hours_ago=0, records=200)
    put(db, seed, hours_ago=30, records=200)
    assert admin_client.get(API).json()["alerts"] == []


def test_one_large_export_is_told_once(
    db: Session, seed: Seed, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next day its hour is still within the 24 hours of a small export."""
    late = utcnow().replace(hour=20, minute=0, second=0, microsecond=0) - timedelta(days=2)

    def add(after: int, records: int) -> None:
        db.add(
            AccessTally(
                club_id=seed.club.id,
                user_id=seed.coach.id,
                hour=late + timedelta(hours=after),
                records=records,
            )
        )
        db.commit()

    def found() -> list[tuple[int, int]]:
        return [(a.count, (a.at - late).days) for a in watch.alerts(db, seed.club.id)]

    add(0, 400)
    add(2, 5)
    assert found() == [(405, 0)]  # the same evening: one warning with the whole number
    add(12, 10)
    assert found() == [(405, 0)]
    add(14, 295)  # with the ten before it a new large amount
    assert len(found()) == 2


class Post:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send(self, _s: object, _c: object, _club: str, to: str, _subject: str, text: str) -> bool:
        self.sent.append((to, text))
        return True


def test_one_letter_a_day_to_the_superadmin_and_old_numbers_go(
    db: Session, seed: Seed, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed.admin.email = "head@example.com"
    seed.coach.email = "coach@example.com"
    put(db, seed, cards=150)
    put(db, seed, hours_ago=24 * (watch.KEEP_DAYS + 1), cards=500)
    post = Post()
    monkeypatch.setattr(watch, "mailer_for", lambda *_a: post)
    assert watch.run(db, settings) == 1
    assert [to for to, _t in post.sent] == ["head@example.com"]
    assert "Coach" in post.sent[0][1] and "150" in post.sent[0][1]
    assert watch.run(db, settings) == 0 and len(post.sent) == 1
    assert tally(db) == [(150, 0)]


NOON = (utcnow() - timedelta(days=1)).replace(hour=12, minute=40, second=0, microsecond=0)


def at_noon(
    db: Session, seed: Seed, *, hours_ago: int = 0, cards: int = 0, records: int = 0
) -> None:
    """A number of the coach, ``hours_ago`` hours before the hour of ``NOON``."""
    db.add(
        AccessTally(
            club_id=seed.club.id,
            user_id=seed.coach.id,
            hour=NOON.replace(minute=0) - timedelta(hours=hours_ago),
            cards=cards,
            records=records,
        )
    )
    db.commit()


def test_cards_on_both_sides_of_the_turn_of_an_hour_add_up(
    db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """99 cards at 11:59 and 99 at 12:00 are 198 within two minutes, not two quiet hours."""
    monkeypatch.setattr(watch, "utcnow", lambda: NOON)
    at_noon(db, seed, hours_ago=1, cards=99)
    at_noon(db, seed, cards=99)
    at_noon(db, seed, hours_ago=4, cards=99)  # hours apart: alone under the limit
    found = watch.alerts(db, seed.club.id)
    assert [(a.kind, a.count, a.at) for a in found] == [("cards", 198, NOON.replace(minute=0))]


def test_a_card_opened_again_after_the_turn_of_the_hour_counts_once(
    admin_client: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    one, two = person(db, seed.club, "Alpha"), person(db, seed.club, "Beta")
    moment = NOON.replace(hour=11, minute=59)
    monkeypatch.setattr(watch, "utcnow", lambda: moment)
    assert admin_client.get(f"/athletes/{one.id}").status_code == 200
    moment = NOON.replace(hour=12, minute=0)
    for a in (one, two):
        assert admin_client.get(f"/athletes/{a.id}").status_code == 200
    assert tally(db) == [(1, 0), (1, 0)]  # two cards in two hours, the first one once
    moment = NOON.replace(hour=13, minute=0)  # an hour later it is a new look at the card
    assert admin_client.get(f"/athletes/{one.id}").status_code == 200
    assert tally(db) == [(1, 0), (1, 0), (1, 0)]


def test_a_much_larger_number_later_the_same_day_is_told_again(
    db: Session, seed: Seed, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed.admin.email = "head@example.com"
    post = Post()
    monkeypatch.setattr(watch, "mailer_for", lambda *_a: post)
    moment = NOON
    monkeypatch.setattr(watch, "utcnow", lambda: moment)

    def opened(n: int) -> None:
        watch._add(db, seed.club.id, seed.coach.id, watch._hour(moment), cards=n)
        db.commit()

    opened(150)
    assert watch.run(db, settings) == 1 and "150" in post.sent[-1][1]
    moment = NOON + timedelta(minutes=5)  # the same hour, after the letter
    opened(100)  # 250: more, but not another matter
    assert watch.run(db, settings) == 0 and len(post.sent) == 1
    opened(2000)  # the whole list is being read now
    assert watch.run(db, settings) == 1 and len(post.sent) == 2
    assert "2250" in post.sent[-1][1] or "2 250" in post.sent[-1][1]
    assert watch.run(db, settings) == 0 and len(post.sent) == 2
    # The page counts the hour as one, however the letters divided it.
    assert [(a.kind, a.count) for a in watch.alerts(db, seed.club.id)] == [("cards", 2250)]
    assert sum(c for c, _r in tally(db)) == 2250


def test_a_letter_about_one_kind_does_not_hide_the_other(
    db: Session, seed: Seed, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed.admin.email = "head@example.com"
    post = Post()
    monkeypatch.setattr(watch, "mailer_for", lambda *_a: post)
    moment = NOON - timedelta(hours=6)
    monkeypatch.setattr(watch, "utcnow", lambda: moment)
    at_noon(db, seed, hours_ago=6, records=400)
    assert watch.run(db, settings) == 1
    moment = NOON
    at_noon(db, seed, cards=150)
    assert watch.run(db, settings) == 1 and len(post.sent) == 2
    assert watch.run(db, settings) == 0


def test_yesterdays_records_within_the_window_do_not_repeat_the_letter(
    db: Session, seed: Seed, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The number told is made of today's and of yesterday evening's: told once."""
    seed.admin.email = "head@example.com"
    post = Post()
    monkeypatch.setattr(watch, "mailer_for", lambda *_a: post)
    monkeypatch.setattr(watch, "utcnow", lambda: NOON)
    at_noon(db, seed, hours_ago=20, records=200)  # the evening before: quiet by itself
    at_noon(db, seed, records=150)
    assert watch.run(db, settings) == 1 and "350" in post.sent[-1][1]
    assert watch.run(db, settings) == 0 and len(post.sent) == 1


def test_a_letter_that_could_not_go_is_tried_for_some_days(
    db: Session, seed: Seed, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mail was down for two days: the warning still goes when it works again; one
    older than the days of trying stays on the page only."""
    seed.admin.email = "head@example.com"
    monkeypatch.setattr(watch, "utcnow", lambda: NOON)
    at_noon(db, seed, hours_ago=48, cards=150)
    at_noon(db, seed, hours_ago=24 * 6, cards=170)

    class Down(Post):
        def send(self, *_a: object) -> bool:
            return False

    monkeypatch.setattr(watch, "mailer_for", lambda *_a: Down())
    assert watch.run(db, settings) == 0
    post = Post()
    monkeypatch.setattr(watch, "mailer_for", lambda *_a: post)
    assert watch.run(db, settings) == 1
    assert len(post.sent) == 1 and "150" in post.sent[0][1] and "170" not in post.sent[0][1]
    assert watch.run(db, settings) == 0
    assert len(watch.alerts(db, seed.club.id)) == 2


def test_what_a_clock_ahead_has_written_does_not_stay(
    admin_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    put(db, seed, hours_ago=-24 * 400, cards=500)
    assert admin_client.get(API).json()["alerts"] == []
    watch.run(db, settings)
    assert tally(db) == []


# ---- records past their period ----------------------------------------------------------------


def test_only_what_is_past_its_period_is_listed(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    old = person(db, seed.club, "Old", left=True)
    person(db, seed.club, "Active")
    recent = person(db, seed.club, "Recent")
    recent.status = "left"
    foreign = other_club(db)
    person(db, foreign, "Foreign", left=True)
    keep = person(db, seed.club, "Keeps")
    for until in (months_before(TODAY, 13), months_before(TODAY, 11), TODAY):
        db.add(
            MedicalCertificate(
                club_id=seed.club.id,
                athlete_id=keep.id,
                issued_on=until - timedelta(days=300),
                valid_until=until,
            )
        )
    for until in (months_before(TODAY, 25), months_before(TODAY, 23), TODAY):
        db.add(
            InsurancePolicy(
                club_id=seed.club.id, athlete_id=keep.id, provider="Test", valid_until=until
            )
        )
    for status, day in (("requested", 13), ("converted", 13), ("declined", 11)):
        db.add(
            Trial(
                club_id=seed.club.id,
                athlete_id=keep.id,
                status=status,
                first_contact_on=months_before(TODAY, day),
            )
        )
    db.commit()
    kinds = {k["kind"]: k for k in admin_client.get(API).json()["kinds"]}
    assert {k: v["past"] for k, v in kinds.items()} == {
        "athlete": 1,
        "medical_certificate": 1,
        "insurance_policy": 1,
        "trial": 1,
    }
    rows = admin_client.get(f"{API}/athlete").json()["rows"]
    assert [r["id"] for r in rows] == [old.id]
    page = admin_client.get(f"{PAGE}/athlete").text
    assert old.id in page and "Foreign" not in page
    # Looking removes nothing.
    db.expire_all()
    assert db.get(Athlete, old.id).deleted_at is None  # type: ignore[union-attr]
    # Every kind can be removed, into the trash.
    for kind in kinds:
        ids = [r["id"] for r in admin_client.get(f"{API}/{kind}").json()["rows"]]
        r = admin_client.post(f"{API}/{kind}/remove", json={"ids": ids, "confirmed": True})
        assert r.status_code == 200 and r.json() == {"removed": 1}, r.text
        assert admin_client.get(f"{API}/{kind}").json()["rows"] == []
    trashed = {i["id"] for i in admin_client.get("/api/v1/admin/trash").json()["items"]}
    assert old.id in trashed and len(trashed) == 4
    entries = db.scalars(select(AuditLog).where(AuditLog.entity_type == "personal_data")).all()
    assert len(entries) == 4 and not any("Old" in (e.summary or "") for e in entries)
    r = admin_client.post(f"/api/v1/admin/trash/athlete/{old.id}/restore")
    assert r.status_code < 300, r.text


def test_money_keeps_the_card(admin_client: TestClient, db: Session, seed: Seed) -> None:
    payer = person(db, seed.club, "Payer", left=True)
    plan = MembershipPlan(club_id=seed.club.id, name="Month", price=500)
    db.add(plan)
    db.flush()
    membership = Membership(
        plan_id=plan.id,
        club_id=seed.club.id,
        athlete_id=payer.id,
        start_date=date(2014, 1, 1),
        end_date=date(2014, 2, 1),
        price=500,
        deleted_at=LONG_AGO,  # in the trash: it may still come back
    )
    db.add(membership)
    db.commit()
    body = admin_client.get(API).json()
    kind = next(k for k in body["kinds"] if k["kind"] == "athlete")
    assert (kind["past"], kind["kept"]) == (0, 1)
    row = admin_client.get(f"{API}/athlete").json()["rows"][0]
    assert row["kept_reason_key"] == "membership.retention.keep"
    r = admin_client.post(f"{API}/athlete/remove", json={"ids": [payer.id], "confirmed": True})
    assert r.status_code == 422
    db.expire_all()
    assert db.get(Athlete, payer.id).deleted_at is None  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("status", "months_ago", "kept"),
    [
        ("requested", 20, True),
        ("scheduled", 20, True),
        ("declined", 2, True),
        ("declined", 20, False),
    ],
)
def test_who_came_back_for_a_trial_stays(
    admin_client: TestClient, db: Session, seed: Seed, status: str, months_ago: int, kept: bool
) -> None:
    back = person(db, seed.club, "Back", left=True)
    db.add(
        Trial(
            club_id=seed.club.id,
            athlete_id=back.id,
            status=status,
            first_contact_on=months_before(TODAY, months_ago),
        )
    )
    db.commit()
    row = admin_client.get(f"{API}/athlete").json()["rows"][0]
    assert row["kept_reason_key"] == ("trials.retention.keep" if kept else None)
    r = admin_client.post(f"{API}/athlete/remove", json={"ids": [back.id], "confirmed": True})
    assert r.status_code == (422 if kept else 200)


@pytest.mark.parametrize(
    ("status", "paid", "kept"),
    [
        ("new", True, True),
        ("issued", False, True),
        ("issued", True, False),
        ("cancelled", False, False),
    ],
)
def test_an_open_or_unpaid_order_keeps_the_card(
    admin_client: TestClient, db: Session, seed: Seed, status: str, paid: bool, kept: bool
) -> None:
    buyer = person(db, seed.club, "Buyer", left=True)
    db.add(
        ShopOrder(
            club_id=seed.club.id, item_name="Gloves", athlete_id=buyer.id, status=status, paid=paid
        )
    )
    db.commit()
    row = admin_client.get(f"{API}/athlete").json()["rows"][0]
    assert row["kept_reason_key"] == ("shop.retention.keep" if kept else None)


@pytest.mark.parametrize("left", [False, True])
def test_the_last_expired_record_stays_while_it_reminds(
    admin_client: TestClient, db: Session, seed: Seed, left: bool
) -> None:
    a = person(db, seed.club, "Late", left=left)

    def add(months_ago: int) -> None:
        until = months_before(TODAY, months_ago)
        both = {"club_id": seed.club.id, "athlete_id": a.id, "valid_until": until}
        db.add(MedicalCertificate(issued_on=until - timedelta(days=300), **both))
        db.add(InsurancePolicy(provider="Test", **both))
        db.commit()

    add(40)
    add(30)
    for kind, module in (("medical_certificate", "medical"), ("insurance_policy", "insurance")):
        rows = admin_client.get(f"{API}/{kind}").json()["rows"]
        reasons = [r["kept_reason_key"] for r in rows]  # the oldest first
        assert reasons == [None, None if left else f"{module}.retention.keep"]
        if not left:
            ids = {"ids": [rows[1]["id"]], "confirmed": True}
            assert admin_client.post(f"{API}/{kind}/remove", json=ids).status_code == 422
            assert f"/{a.id}" in admin_client.get("/attention").text or a.id in (
                admin_client.get("/attention").text
            )
    add(-6)  # a new one: both old ones may go
    for kind in ("medical_certificate", "insurance_policy"):
        rows = admin_client.get(f"{API}/{kind}").json()["rows"]
        assert [r["kept_reason_key"] for r in rows] == [None, None]


def test_nothing_goes_unconfirmed_or_from_outside_the_list(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    old = person(db, seed.club, "Old", left=True)
    active = person(db, seed.club, "Active")
    foreign = person(db, other_club(db), "Foreign", left=True)
    url = f"{API}/athlete/remove"
    assert admin_client.post(url, json={"ids": [old.id]}).status_code == 422
    assert admin_client.post(url, json={"ids": [], "confirmed": True}).status_code == 422
    for bad in (active.id, foreign.id, "nobody"):  # one wrong: none of them goes
        r = admin_client.post(url, json={"ids": [old.id, bad], "confirmed": True})
        assert r.status_code == 422, bad
    assert admin_client.post(f"{API}/nothing/remove", json={"ids": ["x"]}).status_code == 404
    token = page_csrf(admin_client, f"{PAGE}/athlete")
    form = {"csrf_token": token, "ids": old.id}
    r = admin_client.post(f"{PAGE}/athlete/remove", data=form)
    assert r.status_code == 422 and 'id="confirmed-error"' in r.text
    db.expire_all()
    assert {a.deleted_at for a in db.scalars(select(Athlete))} == {None}
    r = admin_client.post(
        f"{PAGE}/athlete/remove", data={**form, "confirmed": "yes"}, follow_redirects=False
    )
    assert r.status_code == 303
    db.expire_all()
    gone = db.scalars(select(Athlete.id).where(Athlete.deleted_at.is_not(None))).all()
    assert gone == [old.id]


def test_the_club_sets_its_periods(admin_client: TestClient, db: Session, seed: Seed) -> None:
    form = {"csrf_token": page_csrf(admin_client, PAGE), "cards": "50", "months_athlete": "240"}
    r = admin_client.post(f"{PAGE}/settings", data=form, follow_redirects=False)
    assert r.status_code == 303
    body = admin_client.get(API).json()
    assert body["limits"] == {"cards": 50, "records": 300}
    assert next(k for k in body["kinds"] if k["kind"] == "athlete")["months"] == 240
    r = admin_client.post(f"{PAGE}/settings", data={**form, "cards": "1", "months_trial": "7"})
    assert r.status_code == 422 and 'id="cards-error"' in r.text
    assert admin_client.get(API).json()["limits"]["cards"] == 50
    r = admin_client.put(f"{API}/settings", json={"months": {"nothing": 12}})
    assert r.status_code == 422
    entry = db.scalars(select(AuditLog).where(AuditLog.entity_type == "personal_data")).one()
    assert "50" in (entry.summary or "")
    assert (entry.summary or "").split(":")[0] in admin_client.get("/admin/audit").text


ROUTES = [
    ("get", API),
    ("put", f"{API}/settings"),
    ("get", f"{API}/athlete"),
    ("post", f"{API}/athlete/remove"),
    ("get", PAGE),
    ("post", f"{PAGE}/settings"),
    ("get", f"{PAGE}/athlete"),
    ("post", f"{PAGE}/athlete/remove"),
]


@pytest.mark.parametrize(("method", "url"), ROUTES)
def test_only_the_superadmin(
    coach_client: TestClient,
    club_admin_client: TestClient,  # noqa: F811
    db: Session,
    seed: Seed,
    method: str,
    url: str,
) -> None:
    old = person(db, seed.club, "Old", left=True)
    for client in (coach_client, club_admin_client):
        kwargs: dict[str, object] = {}
        if method == "put":
            kwargs = {"json": {"limits": {"cards": 2000}}}
        elif url == f"{API}/athlete/remove":
            kwargs = {"json": {"ids": [old.id], "confirmed": True}}
        elif method == "post":
            kwargs = {"data": {"ids": old.id, "confirmed": "yes", "cards": "2000"}}
        r = client.request(method, url, follow_redirects=False, **kwargs)  # type: ignore[arg-type]
        assert r.status_code == 403 and "Old" not in r.text
        assert PAGE not in client.get("/attention").text
    db.expire_all()
    assert db.get(Athlete, old.id).deleted_at is None  # type: ignore[union-attr]
    assert not (db.get(Club, seed.club.id).settings or {}).get("personal_data")  # type: ignore[union-attr]


def test_a_session_left_open_is_asked_again(
    admin_client: TestClient, db: Session, seed: Seed, settings: Settings
) -> None:
    old = person(db, seed.club, "Old", left=True)
    token = page_csrf(admin_client, PAGE)

    def stale() -> None:
        db.execute(update(UserSession).values(confirmed_at=utcnow() - timedelta(minutes=11)))
        db.commit()

    stale()
    body = {"ids": [old.id], "confirmed": True}
    for r in (
        admin_client.put(f"{API}/settings", json={"limits": {"cards": 2000}}),
        admin_client.post(f"{API}/athlete/remove", json=body),
    ):
        assert r.status_code == 403 and r.json()["detail"] == "confirmation_required"
    form = {"csrf_token": token, "ids": old.id, "confirmed": "yes", "cards": "50"}
    for url in (f"{PAGE}/athlete/remove", f"{PAGE}/settings"):
        r = admin_client.post(url, data=form)
        assert r.status_code == 403 and "data-confirm-again-page" in r.text
    db.expire_all()
    assert db.get(Athlete, old.id).deleted_at is None  # type: ignore[union-attr]
    assert admin_client.get(API).json()["limits"]["cards"] != 50
    # Without scripts the password comes with the same form, and is no setting of the club.
    again = {**form, "confirm_again_secret": ADMIN_PASSWORD}
    r = admin_client.post(f"{PAGE}/settings", data=again, follow_redirects=False)
    assert r.status_code == 303, r.text
    assert admin_client.get(API).json()["limits"]["cards"] == 50
    stale()
    r = admin_client.post(f"{PAGE}/settings", data={**again, "cards": "1"})
    assert r.status_code == 422 and ADMIN_PASSWORD not in r.text
    # The password was right: what else is wrong with the form does not count as a try.
    failed = select(func.count()).select_from(LoginAttempt).where(~LoginAttempt.success)
    counted = select(func.max(UserSession.failed_confirms))
    assert (db.scalar(failed), db.scalar(counted)) == (0, 0)
    # A wrong one counts and locks, whatever the form is like.
    limit = settings.login_max_attempts
    for n in range(1, limit + 1):
        stale()
        wrong = {**again, "cards": "1", "confirm_again_secret": "Wrong-Horse-77"}
        assert admin_client.post(f"{PAGE}/settings", data=wrong).status_code == 400
        db.expire_all()
        assert (db.scalar(failed), db.scalar(counted)) == (n, n)
    r = admin_client.post(f"{PAGE}/settings", data={**again, "cards": "60"})
    assert r.status_code == 400 and "data-confirm-again-page" in r.text
    assert admin_client.get(API).json()["limits"]["cards"] == 50


def test_the_months() -> None:
    assert months_before(date(2026, 3, 31), 1) == date(2026, 2, 28)
    assert months_before(date(2026, 1, 15), 12) == date(2025, 1, 15)


def test_the_system_is_not_counted(db: Session, seed: Seed) -> None:
    bind_actor(db, Actor(None, "job", None, seed.club.id))
    watch.count_export(db, 500)
    watch.count_card(db, "x")
    assert tally(db) == []
