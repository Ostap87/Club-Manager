"""One page of the cabinet asks the database for a thing once."""

from __future__ import annotations

from collections import Counter
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.modules.portal.models import PortalLink
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.conftest import Seed


def _asked(parent: TestClient) -> Counter[str]:
    """What the first page asks, with what is asked for."""
    assert parent.get("/my").status_code == 200  # makes the entry code
    asked: Counter[str] = Counter()

    def note(_c: Any, _cur: Any, statement: str, params: Any, _ctx: Any, _many: bool) -> None:
        if statement.startswith("SELECT"):
            asked[f"{statement} {params}"] += 1

    engine = get_db().engine
    event.listen(engine, "before_cursor_execute", note)
    try:
        assert parent.get("/my").status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", note)
    return asked


def _twice(asked: Counter[str]) -> list[str]:
    # The code for the entrance: made where the page begins, read again for the panel.
    return [s for s, n in asked.items() if n > 1 and "FROM attendance_code" not in s]


def test_the_first_page_asks_nothing_twice(app: FastAPI, admin_client: TestClient) -> None:
    child = _athlete(admin_client, "Одноразенко", _born(10))
    parent = _join(app, _invite(admin_client, child, "parent")["url"], "speed.parent")
    asked = _asked(parent)
    assert _twice(asked) == []
    # The club, the disciplines and the parents of the athlete are on the profile alone.
    assert not [s for s in asked if "FROM athlete_parent" in s or "FROM athlete_disc" in s]
    profile = parent.get("/my/profile")
    assert profile.status_code == 200 and "Одноразенко" in profile.text


def test_two_children_share_what_is_the_clubs(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The marks of the tabs need the lines of every child, those of the page included; the
    tournaments of the club are the same for all of them."""
    first = _athlete(admin_client, "Старшенко", _born(12))
    parent = _join(app, _invite(admin_client, first, "parent")["url"], "speed.two")
    second = _athlete(admin_client, "Меншенко", _born(9))
    account = db.scalars(select(PortalLink.user_id).where(PortalLink.athlete_id == first)).one()
    db.add(PortalLink(club_id=seed.club.id, user_id=account, athlete_id=second, relation="parent"))
    db.commit()
    once = ("change_request", "lesson_view", "tournament", "member_club")
    assert not [s for s in _twice(_asked(parent)) if any(f"FROM {t} " in s for t in once)]
