"""``app.core.web.in_turn``: a few pages at once, the others wait, everything else passes."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import anyio
import pytest

from app.core.modules.registry import PagesInTurn
from app.core.web.in_turn import AT_ONCE, InTurnMiddleware, waits

PAGES = (PagesInTurn("/my", besides=("/my/photo",)),)


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    [
        ("GET", "/my", True),
        ("GET", "/my/training", True),
        ("GET", "/myself", False),
        ("GET", "/my/photo/1", False),
        ("POST", "/my/edit", False),
        ("GET", "/athletes", False),
    ],
)
def test_which_requests_wait(method: str, path: str, expected: bool) -> None:
    assert waits(PAGES, method, path) is expected


class Pages:
    """An application whose pages are ready when the test says so."""

    def __init__(self) -> None:
        self.working = 0
        self.ready = anyio.Event()
        self.taken = anyio.Event()  # the phone has the whole page
        self.fails = False

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        self.working += 1
        await self.ready.wait()
        self.working -= 1
        if self.fails:
            raise RuntimeError("no page")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await self.taken.wait()
        await send({"type": "http.response.body", "body": b""})


def _gate(app: Any) -> InTurnMiddleware:
    spec: Any = SimpleNamespace(in_turn=PAGES)
    return InTurnMiddleware(app, specs=[spec])


async def _ask(gate: InTurnMiddleware, path: str, fails: bool = False) -> None:
    async def nothing(*_: Any) -> None:
        return None

    scope = {"type": "http", "method": "GET", "path": path}
    if fails:
        with pytest.raises(RuntimeError):
            await gate(scope, nothing, nothing)
    else:
        await gate(scope, nothing, nothing)


def test_a_few_at_once_and_the_door_goes_past() -> None:
    async def run() -> None:
        app = Pages()
        gate = _gate(app)
        async with anyio.create_task_group() as tasks:
            for _ in range(AT_ONCE + 4):
                tasks.start_soon(_ask, gate, "/my")
            await anyio.wait_all_tasks_blocked()
            assert app.working == AT_ONCE
            tasks.start_soon(_ask, gate, "/attendance/device/x/scan")
            await anyio.wait_all_tasks_blocked()
            assert app.working == AT_ONCE + 1
            app.ready.set()
            # Nobody has taken a page yet, and all of them are made all the same.
            await anyio.wait_all_tasks_blocked()
            assert app.working == 0
            assert gate.turns.value == AT_ONCE
            app.taken.set()
        assert gate.turns.value == AT_ONCE

    anyio.run(run)


def test_a_page_that_fails_gives_its_turn_back() -> None:
    async def run() -> None:
        app = Pages()
        app.fails = True
        app.ready.set()
        gate = _gate(app)
        for _ in range(AT_ONCE + 1):
            with anyio.fail_after(5):
                await _ask(gate, "/my", fails=True)
        assert gate.turns.value == AT_ONCE

    anyio.run(run)


def test_somebody_who_goes_away_leaves_the_queue() -> None:
    async def run() -> None:
        app = Pages()
        gate = _gate(app)
        async with anyio.create_task_group() as tasks:
            for _ in range(AT_ONCE + 2):
                tasks.start_soon(_ask, gate, "/my")
            await anyio.wait_all_tasks_blocked()
            tasks.cancel_scope.cancel()
        assert gate.turns.value == AT_ONCE

    anyio.run(run)
