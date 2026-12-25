"""``app.core.db.read_once``: once a request, and never an old answer after a write."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.db import begin_write, one_request, read_once
from app.core.models import Club
from tests.conftest import Seed

KEY = ("test",)


def _reader(session: Session) -> tuple[list[int], Callable[[], str]]:
    asked: list[int] = []

    def read() -> str:
        asked.append(1)
        return str(session.scalar(select(Club.name)))

    return asked, lambda: read_once(session, KEY, read)


def test_a_request_reads_it_once(db: Session, seed: Seed) -> None:
    asked, name = _reader(one_request(db))
    assert [name(), name(), name()] == ["Test Club"] * 3
    assert len(asked) == 1


def test_elsewhere_it_is_read_every_time(db: Session, seed: Seed) -> None:
    asked, name = _reader(db)
    assert [name(), name()] == ["Test Club"] * 2
    assert len(asked) == 2


def test_what_was_written_is_seen_at_once(db: Session, seed: Seed) -> None:
    _, name = _reader(one_request(db))
    club = db.scalars(select(Club)).one()
    assert name() == "Test Club"
    club.name = "Not flushed"
    assert name() == "Not flushed"
    db.commit()
    assert name() == "Not flushed"
    db.execute(update(Club).values(name="In bulk"))
    assert name() == "In bulk"
    db.rollback()
    assert name() == "Not flushed"


def test_under_the_write_lock_it_is_read_anew(db: Session, seed: Seed) -> None:
    asked, name = _reader(one_request(db))
    name()
    begin_write(db)
    name()
    assert len(asked) == 2
    db.rollback()
