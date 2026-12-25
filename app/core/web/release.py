"""An endpoint that is refused lets its database go before it is left.

The session of a request is closed by its dependency (``core.db.get_session``), and FastAPI
does that through the event loop. A refusal raised under the write lock would keep the lock
until the loop gets to it; an ``async def`` page that waits for the same lock waits inside
the loop, so nobody ever gets to it: the whole program stands still until the wait for the
lock is given up. Here the session is closed where the endpoint ends, in its own thread.

Nothing is lost by it: what a refused endpoint wrote and did not commit went with the session
anyway, only later. ``close`` and not ``rollback``: what was read stays readable."""

from __future__ import annotations

import contextlib
import functools
import inspect
from collections.abc import Callable, Iterable
from typing import Any

import fastapi
from fastapi.routing import APIRoute
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import instance_state
from starlette.concurrency import run_in_threadpool

from app.core.models import User, UserSession

_DONE = "_scm_releases"


def _sessions(values: Iterable[Any]) -> list[Session]:
    """The sessions among the arguments, and those that a page or a service among them holds."""
    found: dict[int, Session] = {}
    for value in values:
        # Not getattr: some properties of a request refuse to be read.
        held = getattr(value, "__dict__", {})
        for one in (value, held.get("session"), held.get("db")):
            if isinstance(one, Session):
                found[id(one)] = one
    return list(found.values())


def _let_go(values: Iterable[Any]) -> None:
    for session in _sessions(values):
        if not session.is_active:  # a write failed: nothing can be read before this
            with contextlib.suppress(SQLAlchemyError):
                session.rollback()
        # Who is signed in: the page that tells the refusal shows them, and a lock or a
        # rollback has made the session forget what it had read.
        for row in list(session.identity_map.values()):
            if isinstance(row, User | UserSession) and instance_state(row).expired_attributes:
                with contextlib.suppress(SQLAlchemyError):
                    session.refresh(row)
        session.close()


async def off_the_loop[R](work: Callable[..., R], *args: Any, **options: Any) -> R:
    """The blocking part of an ``async`` endpoint, in the thread pool. When it is refused it
    lets the database go there: back in the loop it may be too late."""

    def run() -> R:
        try:
            return work(*args, **options)
        except BaseException:
            _let_go([*args, *options.values()])
            raise

    return await run_in_threadpool(run)


def releasing(endpoint: Callable[..., Any]) -> Callable[..., Any]:
    """``endpoint``, whose sessions are closed when it ends with an exception."""
    if hasattr(endpoint, _DONE):  # a router included in another one makes its routes anew
        return endpoint

    @functools.wraps(endpoint)
    async def in_the_loop(**values: Any) -> Any:
        try:
            return await endpoint(**values)
        except BaseException:
            _let_go(values.values())
            raise

    @functools.wraps(endpoint)
    def in_a_thread(**values: Any) -> Any:
        try:
            return endpoint(**values)
        except BaseException:
            _let_go(values.values())
            raise

    wrapped = in_the_loop if inspect.iscoroutinefunction(endpoint) else in_a_thread
    setattr(wrapped, _DONE, True)
    return wrapped


class ReleasingRoute(APIRoute):
    """A route whose endpoint lets the database go when it is refused."""

    def __init__(self, path: str, endpoint: Callable[..., Any], **options: Any) -> None:
        super().__init__(path, releasing(endpoint), **options)


class APIRouter(fastapi.APIRouter):
    """The router of the whole program, instead of FastAPI's own: SQLite has one write lock for
    everything, so a refusal of any page may stop any other (``test_architecture.py`` looks
    that nobody makes the other one)."""

    def __init__(self, *args: Any, **options: Any) -> None:
        options.setdefault("route_class", ReleasingRoute)
        super().__init__(*args, **options)
