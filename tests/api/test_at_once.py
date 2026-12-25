"""Many people at the same moment, against a server that really answers them side by side
(uvicorn in a thread; every request over a connection of its own): nobody is refused,
nothing stands still, and what may happen once happens once.

How long it takes on a full club: ``scripts/load_test.py``."""

from __future__ import annotations

import socket
import threading
import time
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import httpx
import pytest
import uvicorn
from anyio import to_thread
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.modules.attendance import qr
from app.modules.attendance.models import AttendanceCode, AttendanceSession
from app.modules.membership.models import Membership
from tests.api.test_attendance_qr import Hall, _at, _marks, _path
from tests.api.test_membership_money import _m, _plan
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.api.test_shop import _order
from tests.api.test_shop_stock import _counted
from tests.conftest import club_day

WAIT = 60.0  # far more than any of this takes; a standstill ends in an error, not in a hang


@pytest.fixture
def live(app: FastAPI, admin_client: TestClient) -> Iterator[str]:
    """The application of the test on a port of its own. ``admin_client`` has started it
    (lifespan) already."""
    qr.limiter.reset()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
    config = uvicorn.Config(app, host="127.0.0.1", port=port, lifespan="off", log_config=None)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + WAIT
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.01)
    assert server.started
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(WAIT)


def _headers(client: TestClient) -> dict[str, str]:
    """What the browser of ``client`` sends."""
    cookies = "; ".join(f"{c.name}={c.value}" for c in client.cookies.jar)
    return {"Cookie": cookies, "X-CSRF-Token": client.headers.get("X-CSRF-Token", "")}


def _together(url: str, asks: list[tuple[str, str, Any]], headers: Any = None) -> list[Any]:
    """All of ``asks`` (method, path, JSON) sent at one moment; the answers in order."""
    gate = threading.Barrier(len(asks))

    def ask(one: tuple[str, str, Any]) -> httpx.Response:
        method, path, body = one
        with httpx.Client(base_url=url, headers=headers, timeout=WAIT) as http:
            gate.wait(WAIT)
            return http.request(method, path, json=body)

    with ThreadPoolExecutor(len(asks)) as pool:
        return list(pool.map(ask, asks))


def test_more_pages_at_once_than_threads(
    app: FastAPI, admin_client: TestClient, live: str, db: Session
) -> None:
    """The cabinet opened for the first time, so each page also makes the entry code in a
    session of its own. With fewer connections than requests the threads wait for a
    connection, and those who have one wait for a thread."""
    child = _athlete(admin_client, "Навантаженко", _born(10))
    parent = _join(app, _invite(admin_client, child, "parent")["url"], "load.parent")
    answers = _together(live, [("GET", "/my", None)] * 60, _headers(parent))
    assert Counter(a.status_code for a in answers) == {200: 60}
    codes = select(func.count()).select_from(AttendanceCode)
    assert db.scalar(codes.where(AttendanceCode.athlete_id == child)) == 1


def test_two_families_at_once_see_their_own(
    app: FastAPI, admin_client: TestClient, live: str
) -> None:
    names = ("Перша-Родина", "Друга-Родина")
    who = []
    for n, name in enumerate(names):
        child = _athlete(admin_client, name, _born(10))
        who.append(_join(app, _invite(admin_client, child, "parent")["url"], f"at.once.{n}"))
    paths = ("/my", "/my/profile", "/my/history")
    asks = [("GET", path, None) for path in paths] * 5

    def family(n: int) -> list[str]:
        return [a.text for a in _together(live, asks, _headers(who[n]))]

    with ThreadPoolExecutor(2) as pool:
        for n, pages in enumerate(pool.map(family, (0, 1))):
            assert all(names[n] in p and names[1 - n] not in p for p in pages)


@pytest.mark.sqlite_only("a server has a limit of connections, so the pool has one (app.core.db._pool)")
def test_a_connection_is_never_waited_for(app: FastAPI) -> None:
    """More sessions open than any pool of a fixed size would give, all in use."""
    sessions = [get_db().session() for _ in range(120)]
    try:
        assert [s.scalar(select(1)) for s in sessions] == [1] * 120
    finally:
        for s in sessions:
            s.close()


def test_the_threads_of_the_requests_are_set(app: FastAPI, admin_client: TestClient) -> None:
    portal = admin_client.portal
    assert portal is not None
    limiter = portal.call(to_thread.current_default_thread_limiter)
    assert limiter.total_tokens == app.state.settings.request_threads == 16


def test_one_code_scanned_many_times_at_once(
    admin_client: TestClient, live: str, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    hall = Hall(admin_client)
    _at(monkeypatch, "18:02")
    asks = [("POST", _path(hall.device) + "/scan", {"code": hall.code})] * 8
    told = Counter(a.json()["result"] for a in _together(live, asks))
    assert told == {"marked": 1, "already": 7}
    assert len(_marks(db, hall.athlete)) == 1
    assert db.scalar(select(func.count()).select_from(AttendanceSession)) == 1


def test_the_door_and_the_coach_at_once(
    admin_client: TestClient, live: str, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The coach marks the same athlete while the card is read: one mark, one sheet."""
    hall = Hall(admin_client)
    _at(monkeypatch, "18:02")
    mark = {
        "day": club_day().isoformat(),
        "source": f"group:{hall.group['id']}",
        "time": "18:00",
        "athlete_id": hall.athlete,
        "status": "present",
    }
    asks: list[tuple[str, str, Any]] = [
        ("POST", _path(hall.device) + "/scan", {"code": hall.code}),
        ("POST", "/api/v1/attendance/marks", mark),
    ]
    codes = {a.status_code for a in _together(live, asks * 3, _headers(admin_client))}
    assert codes <= {200, 409, 422}  # a conflict is said, never a failure
    assert len(_marks(db, hall.athlete)) == 1
    assert db.scalar(select(func.count()).select_from(AttendanceSession)) == 1


def test_the_last_thing_in_stock_is_put_aside_once(admin_client: TestClient, live: str) -> None:
    item = _counted(admin_client, {"S": 1})
    orders = [_order(admin_client, item["id"], customer=f"К{n}", size="S")["id"] for n in range(6)]
    asks = [("PATCH", f"/api/v1/shop/orders/{o}", {"status": "ready"}) for o in orders]
    answers = _together(live, asks, _headers(admin_client))
    assert Counter(a.status_code for a in answers) == {200: 1, 422: 5}


def test_a_membership_is_renewed_once(admin_client: TestClient, live: str, db: Session) -> None:
    today = club_day()
    who = _athlete(admin_client, "Подвійний", _born(20))
    span = {
        "start_date": (today - timedelta(days=26)).isoformat(),
        "end_date": (today + timedelta(days=3)).isoformat(),
    }
    old = _m(admin_client, who, _plan(admin_client), **span)["id"]
    url = "/api/v1/membership/renewals"
    [row] = admin_client.post(f"{url}/preview", json={"membership_ids": [old]}).json()["rows"]
    body = {"rows": [{"membership_id": old, "token": row["token"]}]}
    answers = _together(live, [("POST", url, body)] * 5, _headers(admin_client))
    assert Counter(a.status_code for a in answers) == {200: 1, 409: 4}
    held = select(func.count()).select_from(Membership).where(Membership.athlete_id == who)
    assert db.scalar(held) == 2
