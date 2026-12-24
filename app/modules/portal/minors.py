"""The own account of an athlete under 18: the one rule every place asks.

From 15 an athlete may have an account of their own, and until 18 the parents answer for
them. So such an account:

* cannot ask to change the parents or the emergency contact of the card
  (:data:`GUARDED_FIELDS`);
* does not act unseen: what it sends is told to the parents who have the athlete's
  cabinet (:func:`acted_as_minor`, :func:`parent_accounts`; the notifications module
  sends the notice), and the staff sees who sent it (:func:`sent_by_minor`);
* does not see the money while a parent has the cabinet (:func:`parents_pay`); with no
  parent's cabinet it does, so that somebody in the family sees the debt.

Nothing here blocks an action: a minor without a parent's cabinet does what the account
could do before.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from app.core.clock import club_timezone
from app.core.context import ClubContext
from app.core.models import ChangeRequest, Role, User, UserClub
from app.modules.athletes import selfedit
from app.modules.athletes.domain import age_on
from app.modules.athletes.models import Athlete
from app.modules.portal.models import PortalLink
from app.modules.portal.service import ADULT_AGE, Mine, link_valid

# What only the parents (or the staff) change on the card of a minor.
GUARDED_FIELDS: tuple[str, ...] = (
    "emergency_name",
    "emergency_relationship",
    "emergency_phone",
    "parents",
)
FIELD_ERROR = "portal.error.minor_field"
# The staff's mark by what such an account sent.
MARK = "portal.by_minor"


def is_minor(athlete: Athlete, on: date) -> bool:
    return age_on(athlete.birth_date, on) < ADULT_AGE


def own_minor(mine: Mine, today: date) -> bool:
    """The cabinet is the athlete's own and the athlete is under 18."""
    return mine.link.relation == "self" and is_minor(mine.athlete, today)


def guarded(mine: Mine, today: date) -> tuple[str, ...]:
    """The fields of the card this cabinet may not ask to change."""
    return GUARDED_FIELDS if own_minor(mine, today) else ()


def parent_accounts(session: Session, athlete: Athlete, today: date) -> list[str]:
    """The accounts of the parents who have the athlete's cabinet today: a valid link of
    an account that is in use."""
    rows = session.execute(
        select(PortalLink)
        .join(User, User.id == PortalLink.user_id)
        .join(UserClub, (UserClub.user_id == User.id) & (UserClub.club_id == athlete.club_id))
        .where(
            PortalLink.club_id == athlete.club_id,
            PortalLink.athlete_id == athlete.id,
            PortalLink.relation == "parent",
            PortalLink.deleted_at.is_(None),
            PortalLink.ended_at.is_(None),
            User.deleted_at.is_(None),
            User.is_active.is_(True),
            UserClub.role == Role.ATHLETE.value,
        )
    ).scalars()
    return [link.user_id for link in rows if link_valid(link, athlete, today)]


def parents_pay(session: Session, mine: Mine, today: date) -> bool:
    """The money of this athlete is not shown in this cabinet: it is the minor's own and
    a parent has the cabinet too."""
    return own_minor(mine, today) and bool(parent_accounts(session, mine.athlete, today))


def _own_link(
    session: Session, club_id: str, user_id: str, athlete_id: str, *, live: bool
) -> PortalLink | None:
    stmt = select(PortalLink).where(
        PortalLink.club_id == club_id,
        PortalLink.user_id == user_id,
        PortalLink.athlete_id == athlete_id,
        PortalLink.relation == "self",
        PortalLink.deleted_at.is_(None),
    )
    if live:
        stmt = stmt.where(PortalLink.ended_at.is_(None))
    return session.scalars(stmt.order_by(PortalLink.created_at)).first()


def acted_as_minor(
    session: Session, club_id: str, user_id: str | None, athlete_id: str | None, today: date
) -> Athlete | None:
    """The athlete, when ``user_id`` is that athlete's own account and the athlete is
    under 18 today; None for a parent, an adult and the staff."""
    if not user_id or not athlete_id:
        return None
    if _own_link(session, club_id, user_id, athlete_id, live=True) is None:
        return None
    athlete = session.get(Athlete, athlete_id)
    if athlete is None or athlete.club_id != club_id or not is_minor(athlete, today):
        return None
    return athlete


def _local_day(session: Session, club_id: str, moment: datetime) -> date:
    zone: ZoneInfo = club_timezone(session, club_id)
    aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    return aware.astimezone(zone).date()


def _sent_by_minor(
    session: Session, club_id: str, user_id: str | None, athlete_id: str | None, moment: datetime
) -> bool:
    if not user_id or not athlete_id:
        return False
    link = _own_link(session, club_id, user_id, athlete_id, live=False)
    athlete = session.get(Athlete, athlete_id)
    if link is None or athlete is None:
        return False
    return is_minor(athlete, _local_day(session, club_id, moment))


def sent_by_minor(row: Any) -> bool:
    """Whether a record that a cabinet filed (it has ``club_id``, ``created_by``,
    ``athlete_id`` and ``created_at``) was sent by the athlete's own account while the
    athlete was under 18. For the staff's pages: the mark :data:`MARK` by the record."""
    session = object_session(row)
    if session is None:
        return False
    return _sent_by_minor(session, row.club_id, row.created_by, row.athlete_id, row.created_at)


def author_note(session: Session, ctx: ClubContext, cr: ChangeRequest) -> str | None:
    """``change.author_note``: the mark by a request to change an athlete's data that the
    athlete's own account sent while under 18 (a message key)."""
    if cr.entity_type != selfedit.ENTITY:
        return None
    sent = _sent_by_minor(session, cr.club_id, cr.requested_by, cr.entity_id, cr.requested_at)
    return MARK if sent else None
