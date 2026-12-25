"""The athlete's history: which records make a line, whose lines a viewer gets, where they
lead, the filter and the portions. Invented people."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import clock
from app.modules.competitions.models import Registration, Result, Tournament
from app.modules.groups.models import TrainingGroup, TrainingGroupMember
from app.modules.insurance.models import InsurancePolicy
from app.modules.medical.models import MedicalCertificate
from app.modules.membership.models import (
    Membership,
    MembershipFreeze,
    MembershipPlan,
    Payment,
)
from app.modules.regalia.models import RankAward
from app.modules.sport.models import Rank
from tests.api.conftest_b import (
    athlete,
    club,
    disable_module,
    read_by_people,
    set_level,
    without_ids,
)
from tests.api.test_portal import _athlete, _invite, _join
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed

TODAY = date(2026, 3, 18)
HX = {"HX-Request": "true"}


@pytest.fixture(autouse=True)
def today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clock, "_utcnow", lambda: datetime(2026, 3, 18, 10, tzinfo=UTC))


def made(on: date) -> dict[str, datetime]:
    moment = datetime(on.year, on.month, on.day, 9)
    return {"created_at": moment, "updated_at": moment}


class Life:
    """What happened to one athlete, written straight into the tables."""

    def __init__(self, db: Session, seed: Seed, who: str, member_club: str) -> None:
        self.db, self.who, club_id = db, who, seed.club.id
        base = {"club_id": club_id}
        mine = {**base, "athlete_id": who}
        plan = MembershipPlan(**base, name="Місячний", price=Decimal("900"))
        self.group = TrainingGroup(**base, member_club_id=member_club, name="Вечірня")
        self.cup = Tournament(**base, name="Кубок весни", starts_on=date(2026, 4, 5))
        self.old = Tournament(**base, name="Зимовий турнір", starts_on=date(2026, 1, 20))
        db.add_all([plan, self.group, self.cup, self.old])
        db.flush()
        self.first = Membership(
            **mine,
            plan_id=plan.id,
            start_date=date(2026, 1, 10),
            end_date=date(2026, 2, 9),
            price=Decimal("900"),
            **made(date(2026, 1, 8)),
        )
        self.second = Membership(
            **mine,
            plan_id=plan.id,
            start_date=date(2026, 3, 1),
            end_date=date(2026, 3, 31),
            price=Decimal("900"),
            **made(date(2026, 3, 5)),
        )
        db.add_all([self.first, self.second])
        db.flush()
        self.paid = Payment(
            **mine, membership_id=self.first.id, paid_on=date(2026, 1, 9), amount=Decimal("900")
        )
        self.part = Payment(
            **mine, membership_id=self.second.id, paid_on=date(2026, 3, 6), amount=Decimal("400")
        )
        self.entry = Registration(**mine, tournament_id=self.cup.id, **made(date(2026, 3, 10)))
        self.pause = MembershipFreeze(
            **base,
            membership_id=self.first.id,
            start_date=date(2026, 1, 15),
            end_date=date(2026, 1, 19),
        )
        belt = db.scalars(select(Rank).where(Rank.scale == "bjj")).first()
        assert belt is not None
        db.add_all(
            [
                self.paid,
                self.part,
                self.pause,
                self.entry,
                Result(
                    **mine,
                    tournament_id=self.old.id,
                    event_name="Зимовий турнір",
                    event_date=date(2026, 1, 20),
                    place=2,
                ),
                RankAward(**mine, rank_id=belt.id, awarded_on=date(2026, 2, 1), stripes=2),
                TrainingGroupMember(
                    **mine,
                    group_id=self.group.id,
                    joined_on=date(2026, 1, 3),
                    left_on=date(2026, 3, 2),
                ),
                MedicalCertificate(
                    **mine,
                    issued_on=date(2025, 3, 1),
                    valid_until=date(2026, 3, 1),
                    issuer="Лікар Приклад",
                    note="таємна нотатка",
                    **made(date(2025, 3, 2)),
                ),
                InsurancePolicy(
                    **mine,
                    provider="Страхова Приклад",
                    policy_number="AB-77",
                    valid_until=date(2026, 12, 1),
                    **made(date(2026, 2, 20)),
                ),
            ]
        )
        db.commit()


@pytest.fixture
def north(admin_client: TestClient, seed: Seed) -> str:
    assert admin_client.get("/api/v1/ranks").status_code == 200  # the first look adds the belts
    return club(admin_client, "Північ", [seed.coach.id])


def told(client: TestClient, who: str, mine: bool = False, **q: Any) -> dict[str, Any]:
    base = "/api/v1/my/athletes" if mine else "/api/v1/athletes"
    r = client.get(f"{base}/{who}/history", params=q)
    assert r.status_code == 200, r.text
    return dict(r.json())


def texts(out: dict[str, Any]) -> list[str]:
    return [x["text"] for x in out["lines"]]


def test_everything_that_happened_newest_first(
    admin_client: TestClient, db: Session, seed: Seed, north: str
) -> None:
    a = athlete(admin_client, "Повний", north)
    life = Life(db, seed, a, north)
    out = told(admin_client, a)
    assert out["lines"].pop(0)["text"] == "Початок тренувань у клубі"  # today, as every new athlete
    assert [(x["on"], x["kind"]) for x in out["lines"]] == [
        ("2026-03-10", "competition"),
        ("2026-03-06", "payment"),
        ("2026-03-02", "group"),
        ("2026-03-01", "payment"),
        ("2026-03-01", "membership"),
        ("2026-03-01", "document"),
        ("2026-02-20", "document"),
        ("2026-02-14", "membership"),
        ("2026-02-01", "rank"),
        ("2026-01-20", "competition"),
        ("2026-01-15", "membership"),
        ("2026-01-09", "payment"),
        ("2026-01-08", "membership"),
        ("2026-01-03", "group"),
        ("2025-03-02", "document"),
    ]
    said = texts(out)
    assert said[0] == "Заявлено на турнір «Кубок весни», 05.04.2026"
    assert said[1].startswith("Оплата 400") and said[3].startswith("Не сплачено 500")
    assert said[4] == "Оформлено абонемент «Місячний»"
    assert out["lines"][4]["note"] == "Діє з 01.03.2026 до 31.03.2026"
    assert said[5] == "Закінчився термін дії медичної довідки"
    assert said[7] == "Закінчився абонемент «Місячний»"  # five frozen days later
    assert said[8].endswith("пояс, смужок: 2")
    assert said[10] == "Абонемент «Місячний» заморожено по 19.01.2026"
    # Of the documents only that they are there.
    page = admin_client.get(f"/athletes/{a}/history").text
    for secret in ("Лікар Приклад", "таємна", "Страхова Приклад", "AB-77"):
        assert secret not in page and secret not in str(out)
    hrefs = {x["text"]: x["href"] for x in out["lines"]}
    assert hrefs[said[0]] == f"/tournaments/{life.cup.id}"
    assert hrefs[said[2]] == f"/schedule/groups/{life.group.id}"
    for href in {h for h in hrefs.values() if h}:
        assert admin_client.get(href).status_code == 200, href
    profile = admin_client.get(f"/athletes/{a}?tab=history").text
    assert "data-events=" in profile and "Кубок весни" in profile
    assert "data-progress-timeline" not in profile  # said once


def test_a_deleted_record_has_no_line_and_a_lost_page_no_link(
    admin_client: TestClient, db: Session, seed: Seed, north: str
) -> None:
    a = athlete(admin_client, "Видалений", north)
    life = Life(db, seed, a, north)
    gone = datetime(2026, 3, 17)
    life.second.deleted_at = life.part.deleted_at = gone
    life.cup.deleted_at = life.group.deleted_at = gone
    db.commit()
    out = told(admin_client, a)
    said = texts(out)
    assert not [x for x in said if "400" in x or "500" in x]
    assert said.count("Оформлено абонемент «Місячний»") == 1
    plain = {x["text"] for x in out["lines"] if x["href"] is None}
    assert "Заявлено на турнір «Кубок весни», 05.04.2026" in plain
    assert "Додано до групи «Вечірня»" in plain
    life.pause.end_date = None  # frozen until told otherwise: the last day is not known
    life.entry.deleted_at = gone
    db.commit()
    assert "Кубок весни" not in admin_client.get(f"/athletes/{a}/history").text
    bought = told(admin_client, a, kind="membership")["lines"][-1]
    assert bought["note"].startswith("Діє з 10.01.2026, дата закінчення")


def test_a_coach_gets_what_the_rights_open(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed, north: str
) -> None:
    a = athlete(admin_client, "Правовий", north)
    Life(db, seed, a, north)
    body = {"user_id": seed.coach.id, "preset": "none"}
    assert admin_client.post("/api/v1/admin/permissions/preset", json=body).status_code == 200
    assert coach_client.get(f"/athletes/{a}/history").status_code == 403
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    assert told(coach_client, a)["kinds"] == ["club"]
    assert set_level(admin_client, seed, "membership", "read") == 204
    out = told(coach_client, a)
    assert (
        out["kinds"] == ["membership", "club"]
        and "900" not in without_ids(out)
        and "сплачено" not in str(out)
    )
    assert told(coach_client, a, kind="payment")["kind"] == ""  # not a way to learn of them
    assert set_level(admin_client, seed, "membership.payment", "read") == 204
    assert told(coach_client, a)["kinds"] == ["payment", "membership", "club"]
    # The results are open, the pages of the tournaments are not: no link to them.
    assert set_level(admin_client, seed, "athlete.results", "read") == 204
    entry = told(coach_client, a, kind="competition")["lines"][0]
    assert "Кубок весни" in entry["text"] and entry["href"] is None
    disable_module(admin_client, "competitions")
    assert "competition" not in told(coach_client, a)["kinds"]
    south = athlete(admin_client, "Чужий", club(admin_client, "Південь"))
    assert coach_client.get(f"/athletes/{south}/history").status_code == 404
    assert coach_client.get(f"/api/v1/athletes/{south}/history").status_code == 404


def test_no_line_and_no_link_beyond_the_rights(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed, north: str
) -> None:
    a = athlete(admin_client, "Перехідний", north)
    life = Life(db, seed, a, north)
    south = club(admin_client, "Південь")
    base = {"club_id": seed.club.id}
    alien = TrainingGroup(**base, member_club_id=south, name="Чужа група")
    db.add(alien)
    db.flush()
    db.add(
        TrainingGroupMember(
            **base, group_id=alien.id, athlete_id=a, joined_on=date(2025, 9, 1), left_on=TODAY
        )
    )
    db.commit()
    assert "Чужа група" in str(told(admin_client, a, kind="group"))
    body = {"user_id": seed.coach.id, "preset": "none"}
    assert admin_client.post("/api/v1/admin/permissions/preset", json=body).status_code == 200
    for resource in ("athlete.core", "membership.payment", "training.group", "athlete.results"):
        assert set_level(admin_client, seed, resource, "read") == 204, resource
    groups = told(coach_client, a, kind="group")
    assert groups["total"] == 2 and "Чужа група" not in str(groups)  # a group of others
    # A payment is a part of its membership: no sums without the right to the membership.
    assert told(coach_client, a, kind="payment")["kind"] == ""
    assert "сплачено" not in str(told(coach_client, a)).lower()
    assert set_level(admin_client, seed, "membership", "read") == 204
    assert len(told(coach_client, a, kind="payment")["lines"]) == 3
    assert set_level(admin_client, seed, "tournament", "read") == 204
    hrefs = {x["href"] for x in told(coach_client, a)["lines"]} - {None}
    assert f"/tournaments/{life.cup.id}" in hrefs and f"/membership/{life.first.id}" in hrefs
    for href in hrefs:
        assert coach_client.get(href).status_code == 200, href
    # A menu entry hidden from the coach closes its pages: the line stays, the link does not.
    ui_set(admin_client, "nav:/tournaments", False, seed.coach.id)
    entry = told(coach_client, a, kind="competition")["lines"][0]
    assert "Кубок весни" in entry["text"] and entry["href"] is None
    # Whom the debtors are hidden from reads of no debt.
    ui_set(admin_client, "ui:membership.tab.debtors", False, seed.coach.id)
    assert "Не сплачено" not in str(told(coach_client, a))


def test_the_day_is_the_day_of_the_club(
    admin_client: TestClient, db: Session, seed: Seed, north: str
) -> None:
    """22:30 UTC is the next day in Kyiv already."""
    a = athlete(admin_client, "Північний", north)
    life = Life(db, seed, a, north)
    life.entry.created_at = datetime(2026, 3, 9, 22, 30)
    db.commit()
    assert told(admin_client, a, kind="competition")["lines"][0]["on"] == "2026-03-10"


def test_the_filter_and_the_portions(
    admin_client: TestClient, db: Session, seed: Seed, north: str
) -> None:
    a = athlete(admin_client, "Довгий", north)
    life = Life(db, seed, a, north)
    for i in range(45):
        paid = TODAY - timedelta(days=i)
        db.add(
            Payment(
                club_id=seed.club.id,
                athlete_id=a,
                membership_id=life.first.id,
                paid_on=paid,
                amount=Decimal("1"),
            )
        )
    db.commit()
    url = f"/athletes/{a}/history"
    piece = admin_client.get(url, params={"kind": "payment"}, headers=HX)
    assert "<html" not in piece.text and piece.headers["cache-control"] == "no-store"
    assert piece.text.count('data-event="') == 20 and "Показано 20 із 48" in piece.text
    more = re.search(r'id="ev-more" href="([^"]+)"', piece.text)
    assert more and more[1].replace("&amp;", "&") == f"{url}?kind=payment&n=40"
    whole = admin_client.get(url, params={"kind": "payment", "n": "60"}).text
    assert (
        "<html" in whole and whole.count('data-event="') == 48 and 'id="ev-more" href' not in whole
    )
    for odd in ("-1", "abc", "0", "9" * 40):
        assert admin_client.get(url, params={"n": odd, "kind": "<b>"}).text.count("<li ") >= 20


def _cabinet(app: FastAPI, admin: TestClient, who: str, relation: str, name: str) -> TestClient:
    return _join(app, _invite(admin, who, relation)["url"], name)


def test_the_cabinet(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, north: str
) -> None:
    a = _athlete(admin_client, "Дорослий", date(2000, 1, 1), north)
    other = _athlete(admin_client, "Сусід", date(2000, 1, 1), north)
    life = Life(db, seed, a, north)
    c = _cabinet(app, admin_client, a, "self", "grown")
    out = told(c, a, mine=True)
    assert texts(out) == texts(told(admin_client, a))
    # The only page of the cabinet about one record is the coming tournament.
    hrefs = {x["href"] for x in out["lines"]} - {None}
    assert hrefs == {f"/my/tournaments?a={a}#tournament-{life.cup.id}"}
    assert f'id="tournament-{life.cup.id}"' in c.get(f"/my/tournaments?a={a}").text
    page = c.get(f"/my/history?a={a}").text
    assert "Не сплачено" in page and 'href="/membership' not in page
    assert 'href="/my/history' in c.get("/my").text
    assert c.get(f"/api/v1/my/athletes/{other}/history").status_code == 404
    assert "Сусід" not in c.get(f"/my/history?a={other}").text
    assert c.get(f"/athletes/{a}/history").status_code == 403
    disable_module(admin_client, "medical", "athlete")
    assert "довідк" not in " ".join(texts(told(c, a, mine=True)))
    assert admin_client.get("/my/history", follow_redirects=False).status_code == 303


def test_a_minor_whose_parents_pay_sees_no_money(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, north: str
) -> None:
    a = _athlete(admin_client, "Підліток", date(2010, 1, 1), north)
    Life(db, seed, a, north)
    teen = _cabinet(app, admin_client, a, "self", "teen")
    # Nobody else in the family would see the debt.
    assert "payment" in told(teen, a, mine=True)["kinds"]
    parent = _cabinet(app, admin_client, a, "parent", "parent")
    out = told(teen, a, mine=True)
    assert out["parents_pay"] and "payment" not in out["kinds"]
    piece = teen.get(f"/my/history?a={a}&kind=payment", headers=HX).text
    assert "data-parents-pay" in piece and 'data-event="group"' in piece
    assert 'data-event="payment"' not in piece
    assert "Не сплачено" not in piece
    assert "900 ₴" not in piece and "900" not in read_by_people(piece)
    assert "payment" in told(parent, a, mine=True)["kinds"]
