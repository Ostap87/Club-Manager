"""Pages that are opened by many people at the same moment wait their turn.

A message to the parents brings a hundred families to their cabinets at once. Python works
on one of these pages at a time, whatever the number of threads, and pages worked on side
by side hold each other up: twice the work for all, and a card at the door waits among
them. So only ``AT_ONCE`` of them are worked on; the others wait here, in the order they
came, without a thread and without a database connection. Everything else goes past.

Nothing is kept or shared between two requests: each page is made for its own reader.

A module names its pages itself (``ModuleSpec.in_turn``); the core names no module's path."""

from __future__ import annotations

from collections.abc import Iterable

import anyio
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.modules.registry import ModuleSpec, PagesInTurn

AT_ONCE = 3


def _under(path: str, start: str) -> bool:
    return path == start or path.startswith(f"{start}/")


def waits(pages: Iterable[PagesInTurn], method: str, path: str) -> bool:
    return method == "GET" and any(
        _under(path, p.path) and not any(_under(path, b) for b in p.besides) for p in pages
    )


class InTurnMiddleware:
    def __init__(self, app: ASGIApp, *, specs: Iterable[ModuleSpec]) -> None:
        self.app = app
        self.pages = tuple(p for spec in specs for p in spec.in_turn)
        self.turns = anyio.Semaphore(AT_ONCE)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not waits(self.pages, scope["method"], scope["path"]):
            await self.app(scope, receive, send)
            return
        await self.turns.acquire()
        working = True

        def done() -> None:
            nonlocal working
            if working:
                working = False
                self.turns.release()

        async def answered(message: Message) -> None:
            # The page is made: the next one need not wait for a slow phone to take it.
            if message["type"] == "http.response.start":
                done()
            await send(message)

        try:
            await self.app(scope, receive, answered)
        finally:
            done()
