"""One change of an account's sign-in data at a time.

The password, the address, two-step sign-in, the reset links and the administrator's
powers are checked first and written afterwards. Whoever changes one of them holds the
account from the check to the commit, so two requests at the same moment work one after
the other, and the second one checks what the first one left.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from functools import wraps
from typing import Concatenate, Protocol

from sqlalchemy import select
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm import Session

from app.core.db import begin_write
from app.core.errors import NotAuthenticated
from app.core.models import User, UserClub


def let_go(db: Session) -> None:
    """Roll back, so nobody waits for the account while the refusal is being written. What
    the request has read is read again: the error page is made after the session is
    closed, when nothing could be loaded any more."""
    db.rollback()
    for obj in list(db.identity_map.values()):
        with suppress(InvalidRequestError):  # the row is gone meanwhile
            db.refresh(obj)
            if isinstance(obj, User):
                _ = obj.memberships


class _HasSession(Protocol):
    db: Session


def let_go_on_refusal[S: _HasSession, **P, R](
    method: Callable[Concatenate[S, P], R],
) -> Callable[Concatenate[S, P], R]:
    """For a service method that holds an account: a refusal (any exception) lets it go
    at once (``let_go``)."""

    @wraps(method)
    def inner(self: S, /, *args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return method(self, *args, **kwargs)
        except Exception:
            let_go(self.db)
            raise

    return inner


def hold_account(db: Session, user: User) -> None:
    """Hold the account until the transaction ends, and read it and its memberships
    again. SQLite: the database is held for writing; PostgreSQL: the account's row."""
    begin_write(db)
    db.execute(select(User.id).where(User.id == user.id).with_for_update())
    db.refresh(user)
    db.scalars(
        select(UserClub)
        .where(UserClub.user_id == user.id)
        .execution_options(populate_existing=True)
    ).all()
    db.expire(user, ["memberships"])


def hold_own_account(db: Session, user: User) -> None:
    """For what a person does with their own account, or while signing in: the password
    must still be the one the request began with, otherwise they sign in again."""
    began_with = user.password_hash
    hold_account(db, user)
    if user.password_hash != began_with:
        let_go(db)
        raise NotAuthenticated()
