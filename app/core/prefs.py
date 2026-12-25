"""Per-user preferences: small JSON values a user sets for their own view (for example
the dashboard widgets). One row per user, club and key."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import read_once
from app.core.models import UserPref


def _row(db: Session, user_id: str, club_id: str, key: str) -> UserPref | None:
    return db.scalar(
        select(UserPref).where(
            UserPref.user_id == user_id, UserPref.club_id == club_id, UserPref.key == key
        )
    )


def _values(db: Session, user_id: str, club_id: str) -> dict[str, Any]:
    rows = db.scalars(
        select(UserPref).where(UserPref.user_id == user_id, UserPref.club_id == club_id)
    )
    return {row.key: row.value for row in rows}


def get_pref(db: Session, user_id: str, club_id: str, key: str, default: Any = None) -> Any:
    # All of them at once: a page asks for several, one after another.
    kept = read_once(db, ("user_prefs", user_id, club_id), lambda: _values(db, user_id, club_id))
    return kept.get(key, default)


def set_pref(
    db: Session, user_id: str, club_id: str, key: str, value: Any, *, mark: bool = False
) -> None:
    """Store a value (the caller commits). ``None`` removes the preference. ``mark``: the
    program notes something by itself (what was read, which tour was shown), it is no
    choice of the person, and the change log leaves it out."""
    row = _row(db, user_id, club_id, key)
    if row is not None:
        row.audit_silent = mark
    if value is None:
        if row is not None:
            db.delete(row)
        return
    if row is None:
        row = UserPref(user_id=user_id, club_id=club_id, key=key, value=value)
        row.audit_silent = mark
        db.add(row)
    elif row.value != value:
        row.value = value
