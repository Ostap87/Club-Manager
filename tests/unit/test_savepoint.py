"""``app.core.db.savepoint``: a savepoint that belongs to the caller's transaction, on
SQLite too.

On SQLite a plain ``session.begin_nested()`` that is the first write of its transaction
is committed for good when it is released: everybody sees what was written inside, and
the caller's rollback no longer undoes it. Every test here starts with a session that
has only read, as a request has, and looks at the database through another connection.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import String, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from app.core.db import Database, savepoint


class _Base(DeclarativeBase):  # not the application's: its tables are checked elsewhere
    pass


class Note(_Base):
    __tablename__ = "note"

    id: Mapped[int] = mapped_column(primary_key=True)
    text: Mapped[str] = mapped_column(String(20), unique=True)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(f"sqlite:///{(tmp_path / 'notes.db').as_posix()}")
    _Base.metadata.create_all(database.engine)
    yield database
    database.dispose()


@pytest.fixture
def session(db: Database) -> Iterator[Session]:
    """A session that has read and not written: where a request stands when it comes to
    its first savepoint."""
    s = db.session()
    assert s.scalar(select(func.count(Note.id))) == 0
    yield s
    s.close()


def _stored(db: Database) -> list[str]:
    """What is committed: the notes another connection sees."""
    with db.session() as other:
        return sorted(other.scalars(select(Note.text)))


def _mine(session: Session) -> list[str]:
    return sorted(session.scalars(select(Note.text)))


def test_the_first_write_in_a_savepoint_waits_for_the_callers_commit(
    db: Database, session: Session
) -> None:
    with savepoint(session):
        session.add(Note(text="a"))
    assert _mine(session) == ["a"] and _stored(db) == []  # written, not committed
    session.rollback()
    assert _mine(session) == [] and _stored(db) == []  # the caller's rollback undoes it

    with savepoint(session):
        session.add(Note(text="a"))
    assert _stored(db) == []
    session.commit()
    assert _stored(db) == ["a"]  # and the caller's commit keeps it


def test_blocks_one_after_another_are_one_transaction(db: Database, session: Session) -> None:
    """Rows of an import, reminders of a rule: when a later block fails and the caller
    gives the whole thing up, the earlier blocks go too."""
    with savepoint(session):
        session.add(Note(text="first"))
    with pytest.raises(RuntimeError, match="broken"), savepoint(session):
        session.add(Note(text="second"))
        session.flush()
        raise RuntimeError("broken")
    assert _mine(session) == ["first"] and _stored(db) == []
    session.rollback()
    assert _stored(db) == []


@pytest.mark.parametrize("flush", [True, False])
def test_an_exception_inside_gives_up_the_block_only(
    db: Database, session: Session, flush: bool
) -> None:
    """The caller's earlier writes, flushed or not, stay its own: uncommitted, and still
    there to commit. Without a flush in the block the refusal comes when it is left."""
    session.add(Note(text="taken"))
    session.commit()
    session.add(Note(text="earlier"))
    with pytest.raises(IntegrityError), savepoint(session):
        session.add(Note(text="inside"))
        session.add(Note(text="taken"))  # the unique index refuses it
        if flush:
            session.flush()
    assert _mine(session) == ["earlier", "taken"]  # the block is gone, the session works
    assert _stored(db) == ["taken"]  # and nothing was committed on the way
    session.add(Note(text="later"))
    session.commit()
    assert _stored(db) == ["earlier", "later", "taken"]


def test_the_block_can_give_its_writes_up_without_an_exception(
    db: Database, session: Session
) -> None:
    def row(text: str, keep: bool) -> str:
        with savepoint(session) as nested:
            session.add(Note(text=text))
            session.flush()
            if keep:
                return "kept"  # leaving the block keeps what it wrote
            nested.rollback()
            return "given up"

    assert row("a", keep=True) == "kept"
    assert row("b", keep=False) == "given up"
    assert row("c", keep=True) == "kept"
    assert _mine(session) == ["a", "c"] and _stored(db) == []
    session.commit()
    assert _stored(db) == ["a", "c"]


def test_a_savepoint_inside_a_savepoint(db: Database, session: Session) -> None:
    with savepoint(session):
        session.add(Note(text="outer"))
        with pytest.raises(IntegrityError), savepoint(session):
            session.add(Note(text="inner"))
            session.add(Note(text="outer"))
        with savepoint(session):
            session.add(Note(text="inner"))
    assert _mine(session) == ["inner", "outer"] and _stored(db) == []
    session.rollback()
    assert _stored(db) == []


def test_after_a_write_of_the_caller_it_is_a_plain_savepoint(
    db: Database, session: Session
) -> None:
    """The transaction is already open: nothing is begun twice."""
    session.add(Note(text="before"))
    session.flush()
    with savepoint(session):
        session.add(Note(text="inside"))
    assert _stored(db) == []
    session.commit()
    assert _stored(db) == ["before", "inside"]
