"""An error nobody handled: logged, and answered like every other page.

Starlette answers such an error outside every middleware of the application, so its
answer had none of the headers the others have. This one stands inside them: it makes
the answer (the error page, or JSON for the API), and the headers are added on the way
out as for any page.

What is logged in production is where it failed, never what the error says: the text of
an error may quote a name, a phone or the values of a query. In development and in the
tests the error is raised again after the answer, so the server (or the test) shows it
whole.
"""

from __future__ import annotations

import logging
import traceback
from collections.abc import Callable

from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.web.body_limit import was_refused

log = logging.getLogger("scm")


def where_it_failed(scope: Scope, exc: BaseException) -> str:
    """The kinds of the errors (with their causes) and the places in the code: no text of
    an error, no address with its query, no body."""
    kinds: list[str] = []
    seen: set[int] = set()
    link: BaseException | None = exc
    while link is not None and id(link) not in seen:
        seen.add(id(link))
        kinds.append(type(link).__qualname__)
        link = link.__cause__ or (None if link.__suppress_context__ else link.__context__)
    route = scope.get("route")
    # The route as it is written ("/athletes/{athlete_id}"), not the address that was asked.
    path = getattr(route, "path", None) or "(no route)"
    frames = "".join(
        f'  File "{f.filename}", line {f.lineno}, in {f.name}\n'
        for f in traceback.extract_tb(exc.__traceback__)
    )
    return f"Unhandled {' <- '.join(kinds)} at {scope.get('method', '')} {path}\n{frames}"


class UnhandledErrors:
    def __init__(
        self, app: ASGIApp, *, answer: Callable[[Request], Response], reraise: bool
    ) -> None:
        self.app = app
        self.answer = answer
        self.reraise = reraise

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def watched(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, watched)
        except Exception as exc:
            if was_refused(scope):
                raise  # answered by the limit itself, in front of everything
            if not self.reraise:
                log.error("%s", where_it_failed(scope, exc))
            if not started:
                await self.answer(Request(scope))(scope, receive, send)
            if self.reraise:
                raise
