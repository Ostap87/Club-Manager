"""From which day a rule about debts reminds. The clock is the ``now`` of the scan."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.notifications import delivery
from app.modules.notifications.models import Delivery
from tests.api.conftest_b import athlete, club, set_level
from tests.api.test_cabinet_reminders import TODAY, _now
from tests.api.test_membership_money import _m, _plan
from tests.api.test_notifications import RULES
from tests.conftest import Seed

LATE = (0, 1, 10, 31, 32)
DAYS_AFTER = 3


def _scan(db: Session, day: date = TODAY) -> int:
    db.expire_all()
    return delivery.daily_scan(db, "Europe/Kyiv", _now(day=day))


def _told(db: Session) -> list[str]:
    """Whom the queue names, by surname."""
    db.expire_all()
    titles = db.scalars(select(Delivery.title)).all()
    return sorted(t.split(": ", 1)[1].split()[0] for t in titles)


def _create(c: TestClient, seed: Seed, expect: int = 201, **kw: Any) -> dict[str, Any]:
    body = {
        "name": "Борг",
        "kind": "membership_debt",
        "days_before": DAYS_AFTER,
        "user_ids": [seed.admin.id],
        **kw,
    }
    r = c.post(RULES, json=body)
    assert r.status_code == expect, r.text
    return dict(r.json())


def _patch(c: TestClient, rule: dict[str, Any], expect: int = 200, **kw: Any) -> dict[str, Any]:
    r = c.patch(f"{RULES}/{rule['id']}", json=kw)
    assert r.status_code == expect, r.text
    return dict(r.json())


@pytest.fixture
def debts(admin_client: TestClient, seed: Seed) -> dict[int, str]:
    """People whose reminder day was 0, 1, 10, 31 and 32 days ago: Борг0, Борг1, ..."""
    for resource in ("athlete.core", "membership", "membership.payment"):
        set_level(admin_client, seed, resource, "read")
    home = club(admin_client, "Дім", [seed.coach.id])
    plan = _plan(admin_client)
    out = {}
    for late in LATE:
        a = athlete(admin_client, f"Борг{late}", home)
        start = TODAY - timedelta(days=DAYS_AFTER + late)
        out[late] = _m(admin_client, a, plan, start_date=start.isoformat())["id"]
    return out


def test_switched_off_and_on_again_the_next_day(
    admin_client: TestClient, db: Session, seed: Seed, debts: dict[int, str]
) -> None:
    rule = _create(admin_client, seed, enabled=False)
    assert _scan(db) == 0
    _patch(admin_client, rule, enabled=True)
    _scan(db)
    assert _told(db) == ["Борг0", "Борг1", "Борг10", "Борг31"]
