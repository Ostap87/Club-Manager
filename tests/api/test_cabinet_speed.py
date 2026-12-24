"""One page of the cabinet asks the database for a thing once."""

from __future__ import annotations

from collections import Counter
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event

from app.core.db import get_db
from tests.api.test_portal import _athlete, _born, _invite, _join


def test_the_first_page_asks_nothing_twice(app: FastAPI, admin_client: TestClient) -> None:
    child = _athlete(admin_client, "Одноразенко", _born(10))
    parent = _join(app, _invite(admin_client, child, "parent")["url"], "speed.parent")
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
    # The code for the entrance: made where the page begins, read again for the panel.
    twice = [s for s, n in asked.items() if n > 1 and "FROM attendance_code" not in s]
    assert twice == []
