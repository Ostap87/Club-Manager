"""Is a member club alive for reminders?

A member club (a branch of the installation,
:class:`~app.modules.athletes.models.MemberClub`) that is deleted (it lies in the
administrator's trash) or switched off (its "active" box unticked) produces no scheduled
reminders. This module is the one place that decides it: the scan, the reminder rules
that fire on an event (a medal) and the check right before sending all ask here.

It is deliberately not :func:`app.modules.athletes.queries.live_clubs`, which the rest
of the application uses (coach scope, lists): there a switched-off club keeps its
athletes and coaches. The two differ only for a switched-off club:

- deleted: its athletes are "without a club", as everywhere else. A rule limited to it
  reports on nobody; a rule for all clubs still reports on them to the staff (to
  administrators and the rule's general groups and addresses), but not to their
  cabinets: parents and athletes hear nothing on behalf of a club that is gone;
- switched off: its athletes stay in the club, and nothing about them is reminded.

In both cases a rule limited to the club queues nothing and a destination that belongs
to the club receives nothing. A club that is both switched off and deleted counts as
deleted.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, or_, select
from sqlalchemy.orm import Session

from app.modules.athletes.models import MemberClub
from app.modules.athletes.queries import live_clubs

DELETED = "deleted"
OFF = "off"
# Delivery.last_error of what was queued before the club died (the delivery log).
CANCEL_REASON = {DELETED: "Member club deleted", OFF: "Member club switched off"}


def reminder_clubs() -> Select[tuple[str]]:
    """Ids of the member clubs that produce reminders: not deleted and switched on."""
    return live_clubs().where(MemberClub.is_active.is_(True))


def problems(session: Session, member_club_ids: Iterable[str | None]) -> dict[str, str]:
    """Member club id -> why it produces no reminders (:data:`DELETED` or :data:`OFF`),
    for those of ``member_club_ids`` that produce none. The decision itself: a club
    reminds while it is in :func:`reminder_clubs`; otherwise it is switched off if it
    is still live, and deleted (or gone) if not."""
    ids = list(dict.fromkeys(i for i in member_club_ids if i))
    if not ids:
        return {}
    these = MemberClub.id.in_(ids)
    reminding = {str(i) for i in session.scalars(reminder_clubs().where(these))}
    live = {str(i) for i in session.scalars(live_clubs().where(these))}
    return {i: OFF if i in live else DELETED for i in ids if i not in reminding}


def club_problem(session: Session, member_club_id: str | None) -> str | None:
    """Why the member club produces no reminders, or None when it does. No member club
    at all is not a problem."""
    return problems(session, [member_club_id]).get(member_club_id or "")


def muted(session: Session, member_club_id: str | None) -> bool:
    """The member club of an athlete (or a team) is switched off: nothing about its
    athletes is reminded. A deleted club is not "muted": its athletes are without a
    club."""
    return club_problem(session, member_club_id) == OFF


def alive(column: Any) -> ColumnElement[bool]:
    """Rows that belong to no member club or to one that reminds: the destinations a
    rule sends to, and the athletes whose cabinets it reminds."""
    return or_(column.is_(None), column.in_(reminder_clubs()))


def scope(column: Any, member_club_id: str | None) -> ColumnElement[bool]:
    """The rows (athletes, teams) a rule reports on to the staff, by their member club
    ``column``.

    A rule limited to a member club: the rows of that club while it reminds. A rule for
    all clubs: every row except those of a switched-off club; rows of a deleted club
    count as rows without a club and stay (the cabinets are narrower: :func:`alive`)."""
    if member_club_id:
        return and_(column == member_club_id, column.in_(reminder_clubs()))
    return or_(alive(column), column.not_in(live_clubs()))


def named(session: Session, club_id: str, ids: Iterable[str | None]) -> list[MemberClub]:
    """The member clubs of the tenant with these ids, deleted ones included: a settings
    page names the club of a rule or a destination even when the club is in the trash."""
    wanted = list(dict.fromkeys(i for i in ids if i))
    if not wanted:
        return []
    return list(
        session.scalars(
            select(MemberClub)
            .where(MemberClub.club_id == club_id, MemberClub.id.in_(wanted))
            .order_by(MemberClub.sort_order, MemberClub.name)
        )
    )
