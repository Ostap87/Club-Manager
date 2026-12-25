"""Pages that gather records of many kinds ask the database the same number of times for a
few records and for many: what a row needs is read for the page at once.

Not promised: a request over many records is still read for its own row."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.models import ChangeRequest
from app.modules.athletes.models import WeightEntry
from app.modules.insurance.models import InsurancePolicy
from app.modules.medical.models import MedicalCertificate
from tests.api.conftest_b import athlete, club, enable_widgets, set_level
from tests.api.test_cabinet_request_access import _ask
from tests.api.test_filters_admin import _requests, _trashed, queries
from tests.api.test_membership import _membership, _plan
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.api.test_teams import _add, _team
from tests.conftest import Seed, club_day

FEW, MANY = 2, 12


def _the_same(client: TestClient, address: str, more: Callable[[int], None]) -> str:
    """The page with a few records, then with many; the text of the latter."""

    def ask() -> tuple[int, str]:
        client.get(address)  # what is read once for a process is read here
        with queries() as seen:
            page = client.get(address)
        assert page.status_code == 200
        return len(seen), page.text

    for n in range(FEW):
        more(n)
    few, _ = ask()
    for n in range(FEW, MANY):
        more(n)
    many, text = ask()
    assert many == few, address
    return text


def _certificate(seed: Seed, who: str, days: int, **extra: Any) -> MedicalCertificate:
    return MedicalCertificate(
        club_id=seed.club.id,
        athlete_id=who,
        issued_on=club_day() - timedelta(days=300),
        valid_until=club_day() + timedelta(days=days),
        **extra,
    )


def test_requests_of_every_kind_that_wait(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    set_level(admin_client, seed, "athlete", "propose")
    home = club(admin_client, "Дім", [seed.coach.id])
    plan = _plan(admin_client)
    kinds = 8

    def more(n: int) -> None:
        who = athlete(admin_client, f"Людина{n:02}", home)
        paid = _membership(admin_client, who, plan)["id"]
        team = _team(admin_client, home, name=f"Збірна {n}")["id"]
        member = _add(admin_client, team, who)
        paper = _certificate(seed, who, 30)
        its_own = _team(admin_client, club(admin_client, f"Клуб {n}"))["member_club_id"]
        weight = WeightEntry(
            club_id=seed.club.id, athlete_id=who, weight_kg=60, measured_on=club_day()
        )
        db.add_all([paper, weight])
        db.flush()
        # What was there when it was asked differs from what is there now.
        asked: list[tuple[str, str, str]] = [
            ("athlete", who, "nickname"),
            ("athlete_weight", weight.id, "note"),
            ("medical_certificate", paper.id, "note"),
            ("membership", str(paid), "note"),
            ("team", team, "destination"),
            ("team_member", _member_id(member), "note"),
            ("athlete", who, "disciplines"),
            ("team", team, "member_club_id"),
        ]
        was = {"disciplines": [str(n)], "member_club_id": its_own}
        db.add_all(
            ChangeRequest(
                club_id=seed.club.id,
                entity_type=kind,
                entity_id=record,
                action="update",
                payload={field: "Нове"},
                before={field: was.get(field, "Було інакше")},
                requested_by=seed.coach.id,
                requested_by_name="coach",
            )
            for kind, record, field in asked
        )
        db.commit()

    page = _the_same(admin_client, "/admin/changes", more)
    assert len(_requests(page)) == 30 and f"Знайдено: {kinds * MANY}" in page
    assert page.count("data-change-conflict") == 30


def _member_id(added: Any) -> str:
    roster = added["roster"]
    return str((roster["members"] if isinstance(roster, dict) else roster)[0]["id"])


def test_requests_from_the_cabinets(app: FastAPI, admin_client: TestClient) -> None:
    def more(n: int) -> None:
        kid = _athlete(admin_client, f"Дитина{n:02}", _born(10))
        parent = _join(app, _invite(admin_client, kid, "parent")["url"], f"mama_{n:02}")
        _ask(parent, kid)

    page = _the_same(admin_client, "/admin/changes", more)
    assert len(_requests(page)) >= MANY


def test_deleted_athletes_with_their_papers(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Дім")

    def more(n: int) -> None:
        who = athlete(admin_client, f"Людина{n:02}", home)
        gone = athlete(admin_client, f"Стерта{n:02}", home)
        db.add_all(
            [
                _certificate(seed, who, 30, deleted_at=utcnow()),
                _certificate(seed, gone, 30),
                InsurancePolicy(
                    club_id=seed.club.id,
                    athlete_id=gone,
                    provider="Страхова",
                    policy_number=f"П-{n}",
                    valid_from=club_day(),
                    valid_until=club_day(),
                ),
            ]
        )
        db.commit()
        assert admin_client.delete(f"/api/v1/athletes/{gone}").status_code == 204

    page = _the_same(admin_client, "/admin/trash", more)
    assert len(_trashed(page)) == 2 * MANY


def test_what_needs_attention(admin_client: TestClient, db: Session, seed: Seed) -> None:
    home, plan = club(admin_client, "Дім"), _plan(admin_client)

    def more(n: int) -> None:
        who = athlete(admin_client, f"Людина{n:02}", home)
        _membership(admin_client, who, plan)  # nobody has paid it
        db.add(_certificate(seed, who, 3))
        db.commit()

    page = _the_same(admin_client, "/attention", more)
    open_now = re.search(r'data-attention-tab="open">[^<]*<span[^>]*>(\d+)<', page)
    assert open_now is not None and int(open_now[1]) >= 2 * MANY
    # One kind of them, by name.
    page = admin_client.get("/attention?source=medical.certificate").text
    assert "Людина00" in page


# What a block of the home page and "needs attention" on the same page both go through.
READ_ONCE = (
    "membership",
    "membership_payment",
    "medical_certificate",
    "insurance_policy",
    "tg_chat",
    "tournament",
)


def test_the_home_page_reads_the_lists_once(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    home, plan = club(admin_client, "Дім", [seed.coach.id]), _plan(admin_client)
    for resource in ("membership", "membership.payment", "medical", "athlete.insurance"):
        assert set_level(admin_client, seed, resource, "read") == 204
    for client in (admin_client, coach_client):
        enable_widgets(client, "medical_overview", "insurance_expiry")

    def more(n: int) -> None:
        who = athlete(admin_client, f"Людина{n:02}", home)
        _membership(admin_client, who, plan)
        policy = InsurancePolicy(
            club_id=seed.club.id,
            athlete_id=who,
            provider="Поліс",
            valid_from=club_day() - timedelta(days=300),
            valid_until=club_day() + timedelta(days=3),
        )
        db.add_all([_certificate(seed, who, 3), policy])
        db.commit()

    page = _the_same(admin_client, "/?home=1", more)
    assert "Людина" in page
    for client in (admin_client, coach_client):
        with queries() as seen:
            assert client.get("/?home=1").status_code == 200
        for table in READ_ONCE:
            # The records themselves, not a count of them or a part of another question.
            lists = [q for q in seen if re.match(rf"SELECT {table}\.\S+, [^()]*FROM {table} ", q)]
            assert len(lists) == len(set(lists)), table


@pytest.mark.parametrize("address", ["/admin/audit", "/admin/audit/export"])
def test_the_change_log(admin_client: TestClient, address: str) -> None:
    home = club(admin_client, "Дім")

    def more(n: int) -> None:
        athlete(admin_client, f"Людина{n:02}", home)

    page = _the_same(admin_client, f"{address}?entity_type=athlete", more)
    assert "Людина11" in page
