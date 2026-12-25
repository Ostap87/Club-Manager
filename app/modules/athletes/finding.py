"""The search line of a list whose rows are of an athlete and of a thing: an issue of
equipment, an order of the shop. «Коваль кімоно» finds the kimono of Коваль, a phone or a
birth date finds the athlete (by the right of the viewer).

    found = people_and_things(session, visible_athletes, perms, q)
    ids = [r.id for r in rows if found(r.athlete_id, r.item_name)]
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import Select
from sqlalchemy.orm import Session

from app.core.rbac.service import PermissionService
from app.core.search import matches, words
from app.modules.athletes import queries
from app.modules.athletes.models import Athlete


def people_and_things(
    session: Session, athletes: Select[Any], perms: PermissionService, q: str
) -> Callable[..., bool]:
    """``found(athlete_id, *texts)``. ``athletes``: those the viewer may see the names of;
    a row of any other athlete is found by its texts only."""
    if not q.strip():
        return lambda _athlete_id, *_texts: True
    terms = words(q)
    names = {
        athlete_id: text
        for athlete_id, text in session.execute(
            athletes.with_only_columns(Athlete.id, Athlete.search_text)
        )
    }
    asked = queries.search(
        q, contacts=perms.can_read("athlete.contacts"), births=perms.can_read("athlete.core")
    )
    people = set(session.scalars(athletes.with_only_columns(Athlete.id).where(asked)))

    def found(athlete_id: str | None, *texts: str | None) -> bool:
        if athlete_id in people:
            return True
        return bool(terms) and matches(terms, names.get(athlete_id or ""), *texts)

    return found
