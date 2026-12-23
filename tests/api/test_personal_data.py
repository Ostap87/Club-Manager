"""Warnings about unusually many opened or exported cards, and the records past their
period: what is counted, what is never stored, who may look, what is never removed."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core import watch
from app.core.audit.service import bind_actor
from app.core.config import Settings
from app.core.context import Actor
from app.core.db import utcnow
from app.core.models import AccessTally, AuditLog, Club
from app.core.retention import months_before
from app.modules.athletes.models import Athlete
from app.modules.insurance.models import InsurancePolicy
from app.modules.medical.models import MedicalCertificate
from app.modules.membership.models import Membership, MembershipPlan
from app.modules.trials.models import Trial
from tests.api.test_backup_api import club_admin_client  # noqa: F401 - a fixture
from tests.conftest import Seed, club_day, page_csrf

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
    for until in (months_before(TODAY, 25), months_before(TODAY, 23)):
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


def test_the_months() -> None:
    assert months_before(date(2026, 3, 31), 1) == date(2026, 2, 28)
    assert months_before(date(2026, 1, 15), 12) == date(2025, 1, 15)


def test_the_system_is_not_counted(db: Session, seed: Seed) -> None:
    bind_actor(db, Actor(None, "job", None, seed.club.id))
    watch.count_export(db, 500)
    watch.count_card(db, "x")
    assert tally(db) == []
