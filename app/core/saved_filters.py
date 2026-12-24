"""«Мої фільтри»: a few sets of filters a person keeps for a list and opens by one tap.

A set is a name and the parameters of the list's address, kept in the person's own
preferences (``filters.<list>``) without what was typed about a person: the search line and
the birth date are left out. A set opens the list as any address does, so it shows only
what the person may see on that day.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import Actor
from app.core.db import begin_write
from app.core.models import User
from app.core.prefs import get_pref, set_pref

MAX_SETS = 5
MAX_NAME = 40
MAX_QUERY = 1500
_PARAM = re.compile(r"[a-z][\w.]{0,60}")
# What says something of a person, and what is of one visit or of the look only.
_LEFT_OUT = frozenset({"q", "f.born.min", "f.born.max", "panel", "page", "view", "csrf_token"})

# The lists that keep sets: the key of the ``FilterBar`` and its address.
LISTS = {
    "athletes": "/athletes",
    "membership": "/membership",
    "journal": "/attendance/sessions",
    "groups": "/schedule/groups",
    "private": "/private-trainings",
    "trials": "/trials",
    "tournaments": "/tournaments",
    "results": "/results",
    "grading": "/grading",
    "medical": "/medical",
    "insurance": "/insurance",
    "issues": "/equipment/issues",
    "orders": "/shop/orders",
    "accounts": "/admin/users",
}


@dataclass(frozen=True)
class SavedSet:
    name: str
    query: str
    href: str


def _pairs(query: str) -> list[tuple[str, str]]:
    try:
        return parse_qsl(query[: MAX_QUERY * 2], max_num_fields=200)
    except ValueError:
        return []


def address(key: str, query: str) -> str:
    """The list with the same parameters: for the way back, the search included."""
    found = [(k, v) for k, v in _pairs(query) if _PARAM.fullmatch(k)]
    return f"{LISTS[key]}?{urlencode(found)}" if found else LISTS[key]


def kept(query: str) -> str:
    """The parameters a set keeps, in one form for comparing."""
    found = {(k, v) for k, v in _pairs(query) if _PARAM.fullmatch(k) and k not in _LEFT_OUT}
    return urlencode(sorted(found))


def _pref(key: str) -> str:
    return f"filters.{key}"


def sets(db: Session, actor: Actor, key: str) -> list[SavedSet]:
    if key not in LISTS or not actor.user_id or actor.club_id is None:
        return []
    raw = get_pref(db, actor.user_id, actor.club_id, _pref(key), [])
    out = []
    for row in raw if isinstance(raw, list) else []:
        if isinstance(row, dict) and row.get("name") and row.get("query"):
            name, query = str(row["name"]), str(row["query"])
            out.append(SavedSet(name, query, address(key, query)))
    return out[:MAX_SETS]


def _lock(db: Session, actor: Actor) -> None:
    """One change of a person's sets at a time: two saves at once keep both."""
    begin_write(db)
    db.execute(select(User.id).where(User.id == actor.user_id).with_for_update())


def _write(db: Session, actor: Actor, key: str, found: list[SavedSet]) -> None:
    assert actor.user_id and actor.club_id is not None
    value = [{"name": s.name, "query": s.query} for s in found]
    set_pref(db, actor.user_id, actor.club_id, _pref(key), value or None)


def save(db: Session, actor: Actor, key: str, name: str, query: str) -> bool:
    """Keep a set (the caller commits); one of the same name is replaced. False: nothing
    to keep, or there are already ``MAX_SETS``."""
    if key not in LISTS or not actor.user_id or actor.club_id is None:
        return False
    name = " ".join(name.split())[:MAX_NAME]
    text = kept(query)
    if not name or not text or len(text) > MAX_QUERY:
        return False
    _lock(db, actor)
    found = sets(db, actor, key)
    new = SavedSet(name, text, "")
    same = [i for i, s in enumerate(found) if s.name.casefold() == name.casefold()]
    if same:
        found[same[0]] = new
    elif len(found) >= MAX_SETS:
        return False
    else:
        found.append(new)
    _write(db, actor, key, found)
    return True


def remove(db: Session, actor: Actor, key: str, name: str) -> None:
    if key not in LISTS or not actor.user_id or actor.club_id is None:
        return
    _lock(db, actor)
    found = sets(db, actor, key)
    left = [s for s in found if s.name != name]
    if len(left) != len(found):
        _write(db, actor, key, left)
