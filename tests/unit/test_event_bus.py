"""The event bus: an event reaches its subscribers after the transaction it was published
in is really committed, and never otherwise.

SQLAlchemy calls ``after_commit`` also when a savepoint is released. A subscriber works
in a session of its own, so an event dispatched at that moment finds nothing: the row is
not committed yet. Every test here uses a temporary SQLite file and a subscriber that
looks the row up through its own session, as ``notifications/jobs.py`` does.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlalchemy import String, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from app.core.db import Database, savepoint
from app.core.events.bus import DomainEvent, EventBus


class _Base(DeclarativeBase):  # not the application's: its tables are checked elsewhere
    pass


class Request(_Base):
    __tablename__ = "request"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(20), unique=True)


@dataclass(frozen=True, kw_only=True)
class Proposed(DomainEvent):
    row: str  # the name of the request the event is about


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(f"sqlite:///{(tmp_path / 'bus.db').as_posix()}")
    _Base.metadata.create_all(database.engine)
    yield database
    database.dispose()


@pytest.fixture
def session(db: Database) -> Iterator[Session]:
    s = db.session()
    yield s
    s.close()


class Subscriber:
    """Told about a request, it looks the row up in a session of its own."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.found: list[tuple[str, bool]] = []  # (the event's row, was it there?)

    def __call__(self, evt: Proposed) -> None:
        with self.db.session() as own:
            there = own.scalar(select(Request.id).where(Request.name == evt.row))
        self.found.append((evt.row, there is not None))


@pytest.fixture
def told(db: Database) -> Subscriber:
    return Subscriber(db)


@pytest.fixture
def bus(told: Subscriber) -> EventBus:
    bus = EventBus()
    bus.subscribe(Proposed, told)
    return bus


def _propose(bus: EventBus, session: Session, name: str) -> None:
    session.add(Request(name=name))
    session.flush()
    bus.publish(session, Proposed(club_id="club", row=name))


def test_an_event_published_in_a_savepoint_waits_for_the_commit(
    bus: EventBus, session: Session, told: Subscriber
) -> None:
    with savepoint(session):
        _propose(bus, session, "a")
    assert told.found == []  # the savepoint is released; nothing is committed, nobody is told
    _propose(bus, session, "b")
    assert told.found == []
    session.commit()
    # Once each, in the order published, and the subscriber found the rows.
    assert told.found == [("a", True), ("b", True)]
    session.commit()
    assert len(told.found) == 2


def test_a_savepoint_that_is_rolled_back_takes_only_its_own_events(
    bus: EventBus, session: Session, told: Subscriber
) -> None:
    _propose(bus, session, "before")
    with pytest.raises(IntegrityError), savepoint(session):
        _propose(bus, session, "inside")
        _propose(bus, session, "before")  # refused: the savepoint is rolled back
    with savepoint(session) as nested:
        _propose(bus, session, "given up")
        nested.rollback()
    with savepoint(session):
        _propose(bus, session, "kept")
    assert told.found == []
    session.commit()
    assert told.found == [("before", True), ("kept", True)]


def test_a_rollback_of_the_transaction_tells_nobody(
    bus: EventBus, session: Session, told: Subscriber
) -> None:
    _propose(bus, session, "a")
    with savepoint(session):
        _propose(bus, session, "b")
    session.rollback()
    session.commit()
    assert told.found == []
    # The session goes on: what it publishes next is told as usual.
    _propose(bus, session, "c")
    session.commit()
    assert told.found == [("c", True)]


def test_a_subscriber_that_fails_stops_neither_the_others_nor_the_commit(
    bus: EventBus, session: Session, told: Subscriber, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(_evt: Proposed) -> None:
        raise RuntimeError("no network")

    first = EventBus()
    first.subscribe(Proposed, broken)
    first.subscribe(Proposed, told)
    _propose(first, session, "a")
    with caplog.at_level(logging.ERROR, logger="app.core.events.bus"):
        session.commit()
    assert told.found == [("a", True)]
    assert any("Event handler failed for Proposed" in r.getMessage() for r in caplog.records)
