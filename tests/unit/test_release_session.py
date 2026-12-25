"""A refused endpoint lets the database go at once (``app.core.web.release``)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.db import Base
from app.core.models import User
from app.core.web.release import off_the_loop, releasing


class Refused(Exception):
    pass


@dataclass
class Service:
    session: Session


@dataclass
class PageLike:
    db: Session


class Touchy:
    """Like a request without the session middleware."""

    @property
    def session(self) -> Any:
        raise AssertionError("not to be read")


@pytest.fixture
def session() -> Any:
    engine = create_engine("sqlite://")
    with Session(engine) as one:
        yield one
    engine.dispose()


def _refuse(**values: Any) -> None:
    raise Refused


@pytest.mark.parametrize("hold", [lambda s: s, Service, PageLike])
def test_the_session_is_closed_whoever_holds_it(session: Session, hold: Any) -> None:
    session.execute(text("select 1"))
    assert session.in_transaction()
    with pytest.raises(Refused):
        releasing(_refuse)(one=hold(session), request=Touchy())
    assert not session.in_transaction()


def test_work_in_the_thread_pool_lets_go_before_the_loop_hears_of_it(session: Session) -> None:
    seen: list[bool] = []
    close = session.close

    def closing() -> None:
        try:
            asyncio.get_running_loop()
            seen.append(True)
        except RuntimeError:
            seen.append(False)
        close()

    session.close = closing  # type: ignore[method-assign]

    def work(service: Service) -> None:
        service.session.execute(text("select 1"))
        raise Refused

    with pytest.raises(Refused):
        asyncio.run(off_the_loop(work, Service(session)))
    assert seen == [False]
    assert not session.in_transaction()


def test_after_a_failed_write_the_signed_in_person_is_still_known(session: Session) -> None:
    Base.metadata.create_all(session.connection())
    me = User(username="me", password_hash="x", display_name="Me")
    session.add(me)
    session.commit()

    def fails(db: Session) -> None:
        db.add(User(username="me", password_hash="x", display_name="Me again"))
        try:
            db.flush()
        except IntegrityError as exc:
            raise Refused from exc

    with pytest.raises(Refused):
        releasing(fails)(db=session)
    assert me not in session
    assert me.display_name == "Me"


def test_an_answer_leaves_the_session_open(session: Session) -> None:
    def answers(db: Session) -> int:
        return db.scalar(text("select 1")) or 0

    assert releasing(answers)(db=session) == 1
    assert session.in_transaction()
