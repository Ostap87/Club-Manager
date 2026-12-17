"""``app.core.storage.put_for_row`` / ``delete_after_commit``: a stored file follows the
transaction of the row that names it. A file written for a save that is given up goes
again; a file a row no longer names goes only once that is committed.

Each test starts with a session that has read and not written, as a request has, and a
storage of its own in a temporary folder.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import String, func, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from app.core.db import Database, savepoint
from app.core.storage import LocalStorage, delete_after_commit, put_for_row


class _Base(DeclarativeBase):  # not the application's tables
    pass


class Doc(_Base):
    __tablename__ = "doc"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(80))


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(f"sqlite:///{(tmp_path / 'docs.db').as_posix()}")
    _Base.metadata.create_all(database.engine)
    yield database
    database.dispose()


@pytest.fixture
def session(db: Database) -> Iterator[Session]:
    s = db.session()
    assert s.scalar(select(func.count(Doc.id))) == 0
    yield s
    s.close()


@pytest.fixture
def storage(tmp_path: Path) -> LocalStorage:
    return LocalStorage(tmp_path / "uploads")


def _key(n: int) -> str:
    return f"club/docs/file{n}.pdf"


def _save(session: Session, storage: LocalStorage, n: int) -> str:
    """What a form does: store the upload, then add the row that names it."""
    key = _key(n)
    put_for_row(session, storage, key, b"%PDF-1.4 " + str(n).encode())
    session.add(Doc(key=key))
    session.flush()
    return key


def test_a_file_of_a_save_that_is_rolled_back_is_removed(
    session: Session, storage: LocalStorage
) -> None:
    key = _save(session, storage, 1)
    assert storage.exists(key)
    session.rollback()
    assert not storage.exists(key)


def test_a_file_of_a_save_that_is_committed_stays(session: Session, storage: LocalStorage) -> None:
    key = _save(session, storage, 1)
    session.commit()
    assert storage.exists(key)
    session.rollback()  # a later rollback is another transaction
    assert storage.exists(key)


def test_a_request_that_ends_without_a_commit_leaves_no_file(
    db: Database, storage: LocalStorage
) -> None:
    """A form that fails after the upload was stored: the request's session is closed
    without a commit, and the file goes with it."""
    s = db.session()
    s.scalar(select(func.count(Doc.id)))
    key = _save(s, storage, 1)
    s.close()
    assert not storage.exists(key)


def test_a_failed_commit_leaves_no_file(session: Session, storage: LocalStorage) -> None:
    """The commit itself fails (here: a row the database refuses): no file is left."""
    key = _save(session, storage, 1)
    session.add(Doc(id=1, key="duplicate"))  # the id the first row already has
    with pytest.raises(Exception):  # noqa: B017 - whichever error the database gives
        session.commit()
    session.rollback()
    assert not storage.exists(key)


def test_a_savepoint_takes_its_own_files_only(session: Session, storage: LocalStorage) -> None:
    kept = _save(session, storage, 1)
    with savepoint(session) as nested:
        given_up = _save(session, storage, 2)
        nested.rollback()
    assert not storage.exists(given_up) and storage.exists(kept)
    with savepoint(session):
        released = _save(session, storage, 3)
    assert storage.exists(released)  # released is not committed: it waits for the caller
    session.rollback()
    assert not storage.exists(kept) and not storage.exists(released)


def test_a_dropped_file_waits_for_the_commit(session: Session, storage: LocalStorage) -> None:
    old = _save(session, storage, 1)
    session.commit()
    delete_after_commit(session, storage, [old, None, ""])
    assert storage.exists(old)
    session.rollback()  # the row still names it
    assert storage.exists(old)
    delete_after_commit(session, storage, [old])
    session.commit()
    assert not storage.exists(old)


def test_a_replace_that_fails_keeps_the_old_file_and_drops_the_new(
    session: Session, storage: LocalStorage
) -> None:
    old = _save(session, storage, 1)
    session.commit()

    def replace(n: int) -> str:
        doc = session.scalars(select(Doc)).one()
        new = _key(n)
        put_for_row(session, storage, new, b"new")
        delete_after_commit(session, storage, [doc.key])
        doc.key = new
        session.flush()
        return new

    failed = replace(2)
    session.rollback()
    assert storage.exists(old) and not storage.exists(failed)
    done = replace(3)
    session.commit()
    assert not storage.exists(old) and storage.exists(done)


def test_a_drop_asked_in_a_savepoint_that_is_rolled_back_is_forgotten(
    session: Session, storage: LocalStorage
) -> None:
    old = _save(session, storage, 1)
    session.commit()
    with savepoint(session) as nested:
        delete_after_commit(session, storage, [old])
        nested.rollback()
    session.commit()
    assert storage.exists(old)


def test_a_file_stored_before_anything_was_read_still_goes_with_the_session(
    db: Database, storage: LocalStorage
) -> None:
    """A form that stores its upload as the first thing it does, then fails before any
    statement: the session is closed with no transaction it began, and the file goes."""
    s = db.session()
    key = _key(1)
    put_for_row(s, storage, key, b"%PDF-1.4")
    s.close()
    assert not storage.exists(key)
