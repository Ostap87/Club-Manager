"""The club's clock: "now" and "today" by the club's time zone, not the server's.

A club chooses its zone in the club options (``core.timezone``); one that did not has the
installation's (``SCM_TIMEZONE``). Which day it is decides attendance, the terms of
memberships, schedules and reminders, so code never asks the server's clock
(``date.today()``, ``datetime.now()``) for it:

* with a ``ClubContext`` (routes, services, widgets): ``ctx.today()``,
  ``ctx.local_now()``;
* with a session and a club id (background jobs, event subscribers):
  ``club_today(session, club_id)``, ``club_local_now(session, club_id)``;
* in a route that renders a page, and in its template: ``page.today()``,
  ``page.local_now()``.

"Local now" is the club's wall clock: an aware datetime in the club's zone, for showing
and for taking the date or the time of day from. It is **never stored, bound into a
query or compared with a column**: the SQLite ``DateTime`` type drops the offset
without converting, so the value would land two or three hours off, silently, and a
comparison in Python with a loaded (naive) value raises. A moment that is stored or
compared is ``app.core.db.utcnow()``.

The zone comes from the options cache, so asking costs no query on most calls. Tests set
the time by replacing ``_utcnow``.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, tzinfo
from zoneinfo import ZoneInfo

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core import options, timezones
from app.core.context import Actor, ClubContext
from app.core.db import get_db

log = logging.getLogger(__name__)


def _utcnow() -> datetime:
    """The only place that reads the system clock for the club's time."""
    return datetime.now(UTC)


def local_now_in(zone: tzinfo) -> datetime:
    """The wall clock of a zone: for display and for the date or the time of day, never
    to store or to compare with a column (see the module's docstring)."""
    return _utcnow().astimezone(zone)


def _zone(name: object) -> ZoneInfo:
    return timezones.zone(str(name)) or timezones.installation_zone()


def club_timezone(session: Session, club_id: str) -> ZoneInfo:
    """The zone the club chose; the installation's when it did not, or when what is
    stored is not a zone (the options say so in the log)."""
    return _zone(options.ClubOptions(session, club_id).get(options.TIMEZONE))


def club_local_now(session: Session, club_id: str) -> datetime:
    """The club's wall clock: an aware datetime in the club's zone, for display and for
    taking the date or the time of day. Never store it, bind it into a query or compare
    it with a column (SQLite would keep the local digits as if they were UTC): a stored
    moment is ``app.core.db.utcnow()``."""
    return local_now_in(club_timezone(session, club_id))


def club_today(session: Session, club_id: str) -> date:
    """Which day it is in the club."""
    return club_local_now(session, club_id).date()


def club_context(session: Session, club_id: str, actor: Actor) -> ClubContext:
    """A context that already knows the club's zone. Whoever has a session builds
    contexts with this, so that asking the context for the time needs no session of its
    own later."""
    return ClubContext(club_id=club_id, actor=actor, zone=club_timezone(session, club_id))


def zone_of(club_id: str) -> ZoneInfo:
    """The club's zone for a caller without a database session: a ``ClubContext`` built
    by hand. Taken from the options cache; when the club is not there, read through a
    short session of its own. Without a database the installation's zone answers."""
    name = options.cached_value(club_id, options.TIMEZONE)
    if name is not None:
        return _zone(name)
    try:
        db = get_db()
    except RuntimeError:  # no database in this process (a unit test)
        return timezones.installation_zone()
    try:
        with db.session() as session:
            return club_timezone(session, club_id)
    except SQLAlchemyError:
        log.warning("The time zone of club %s could not be read", club_id, exc_info=True)
        return timezones.installation_zone()
