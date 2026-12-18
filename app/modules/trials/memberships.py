"""What the trials module knows about memberships, without depending on the membership
module: a club may switch memberships off, or the installation may not have the module.

The start days are read through the registry: only while the membership module is
installed and on for the club, from its table as the metadata of the loaded models
describes it (no import of the module). Without it nobody has a membership, so nobody
is counted as converted and every athlete of a recent trial stays a newcomer.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date

from sqlalchemy import Table, select
from sqlalchemy.orm import Session

from app.core.db import Base
from app.core.modules.registry import ModuleAccess, registry

MODULE = "membership"
TABLE = "membership"


def _table(session: Session, club_id: str) -> Table | None:
    if MODULE not in registry or not ModuleAccess(session, club_id).is_enabled(MODULE):
        return None
    table = Base.metadata.tables.get(TABLE)
    if table is None or not {"athlete_id", "start_date", "club_id", "deleted_at"} <= set(
        table.c.keys()
    ):
        return None
    return table


def available(session: Session, club_id: str) -> bool:
    """Is there anything to count a conversion by?"""
    return _table(session, club_id) is not None


def start_days(session: Session, club_id: str, athlete_ids: Iterable[str]) -> dict[str, list[date]]:
    """The start days of the athletes' memberships (not deleted), earliest first."""
    table = _table(session, club_id)
    ids = list(dict.fromkeys(athlete_ids))
    out: dict[str, list[date]] = {}
    if table is None or not ids:
        return out
    for i in range(0, len(ids), 500):
        rows = session.execute(
            select(table.c.athlete_id, table.c.start_date).where(
                table.c.club_id == club_id,
                table.c.deleted_at.is_(None),
                table.c.athlete_id.in_(ids[i : i + 500]),
            )
        )
        for athlete_id, start in rows:
            out.setdefault(athlete_id, []).append(start)
    for days in out.values():
        days.sort()
    return out


def bought_after(starts: list[date], trial_day: date) -> date | None:
    """The first membership that starts strictly after the day of the trial: the purchase
    the trial led to. A membership that starts on the trial day itself is not one (the
    owner's rule: the trial visit is not counted as a membership), nor one from before."""
    return next((d for d in starts if d > trial_day), None)
