"""The largest body of a request, checked before anything reads it.

A form is read before anybody is known (the CSRF check needs its token), and the files of
a form go to the temporary folder as they come. Without a limit a stranger fills that
folder. So the first thing a request meets is this: a declared length above the limit is
refused at once, and a body without a length (sent in chunks) is counted as it comes and
cut off at the limit.

The limit of the installation is the largest file it takes (``SCM_MAX_UPLOAD_MB``) and
some room for the other fields of the form. A module whose route takes more says so
itself (``ModuleSpec.body_limits``); the core names no module's path.

A larger limit is for somebody who signed in: ``signed_in`` is asked (one look at the
session, only for a request with a body on such a route), and a stranger gets the limit
of the installation there too.

The pages keep their own check of each file: between the limit of a file and the limit
of a request the form answers in its own words, as before.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

from starlette.responses import PlainTextResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import Settings
from app.core.modules.registry import ModuleSpec

MB = 1024 * 1024
# Room for everything in a form that is not the file: the text fields, the boundaries.
FORM_MARGIN_MB = 5
BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})
# In the state of a request once it was refused here: what its reader raises after that
# is no failure of the application (``app.core.web.failures``).
REFUSED = "body_refused"


def was_refused(scope: Scope) -> bool:
    return bool(scope.get("state", {}).get(REFUSED))


class BodyTooLarge(Exception):
    """Raised into whoever reads the body once more has come than the route may take.
    The answer (413) is already sent by then."""

    def __init__(self, limit: int) -> None:
        super().__init__("request body too large")
        self.limit = limit


@dataclass(frozen=True)
class BodyLimits:
    default: int  # bytes
    routes: tuple[tuple[re.Pattern[str], int], ...] = ()


def _pattern(path: str) -> re.Pattern[str]:
    """``/athletes/{athlete_id}/edit`` as a pattern: a parameter is one piece of the path."""
    parts = re.split(r"\{[^{}/]+\}", path)
    return re.compile("[^/]+".join(re.escape(part) for part in parts))


def build_limits(settings: Settings, specs: Iterable[ModuleSpec]) -> BodyLimits:
    default = (settings.max_upload_mb + FORM_MARGIN_MB) * MB
    routes = [
        (_pattern(route.path), int((route.files_mb(settings) + FORM_MARGIN_MB) * MB))
        for spec in specs
        for route in spec.body_limits
    ]
    return BodyLimits(default, tuple((p, n) for p, n in routes if n > default))


def limit_for(limits: BodyLimits, path: str) -> int:
    found = [n for pattern, n in limits.routes if pattern.fullmatch(path)]
    return max(found, default=limits.default)


class BodyLimitMiddleware:
    """Added last, so it is the first to see a request. ``refuse`` makes the answer (413
    with the headers every answer has); it gets the request's scope and the limit.
    ``signed_in`` says whether the request comes with a session that is in use."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        limits: BodyLimits,
        refuse: Callable[[Scope, int], Response],
        signed_in: Callable[[Scope], Awaitable[bool]],
    ) -> None:
        self.app = app
        self.limits = limits
        self.refuse = refuse
        self.signed_in = signed_in

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = limit_for(self.limits, scope["path"])
        if limit > self.limits.default and (
            scope["method"] not in BODY_METHODS or not await self.signed_in(scope)
        ):
            limit = self.limits.default
        declared = next(
            (value for name, value in scope["headers"] if name == b"content-length"), None
        )
        if declared is not None:
            try:
                length = int(declared)
            except ValueError:
                await PlainTextResponse("Bad Request", 400)(scope, receive, send)
                return
            if length > limit:
                # Nothing of the body is read: the server closes the connection.
                await self.refuse(scope, limit)(scope, receive, send)
                return

        seen = 0
        started = False
        refused = False
        state = scope.setdefault("state", {})

        async def counted() -> Message:
            nonlocal seen, refused
            if refused:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    # Answered here and now: what the reader makes of the error (a
                    # framework may turn it into an answer of its own) is not sent.
                    refused = True
                    state[REFUSED] = True
                    if not started:
                        await self.refuse(scope, limit)(scope, receive, send)
                    raise BodyTooLarge(limit)
            return message

        async def watched(message: Message) -> None:
            nonlocal started
            if refused:
                return
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted, watched)
        except Exception:
            # The error comes back as it was raised, or inside a group (a middleware that
            # runs the application in a task), or as whatever a reader made of it.
            if not refused:
                raise
