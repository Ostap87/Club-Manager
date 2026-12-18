"""The in-app notice before the automatic removal of deleted records.

Core's daily job (``app.core.trash``) publishes ``TrashPurgeSoon`` once a day at most,
seven days before deleted records go for good. This module tells every administrator
of the club in the application (the bell and the page "Сповіщення"). The letter to the
administrators is core's own and goes as before: core mails it whether a module
receives the event or not (``TrashService.mail_expiring``).

The notice is queued as an in-app delivery and sent by the dispatch job, which asks
right before sending whether the recipient is still an administrator (``ADMIN_KINDS``).
It goes to those who receive notifications in the application (the in-app channel
of their settings, on unless they switched it off); the choice of reminder
topics is not asked, since this notice is not one of them (as for the notices of
change requests). One notice per administrator and event: the dedup key is the day the
records go.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import Role, User, UserClub
from app.core.trash import PAGE, TrashPurgeSoon
from app.modules.notifications.delivery import (
    Recipient,
    dedup_key,
    enabled_for,
    pref_of,
    queue,
    user_channels,
)
from app.modules.notifications.messages import render
from app.modules.notifications.models import Channel
from app.modules.notifications.rules import TRASH_PURGE_SOON

KIND = TRASH_PURGE_SOON


def admins(session: Session, club_id: str) -> list[str]:
    """Ids of the club's active administrators."""
    return list(
        session.scalars(
            select(UserClub.user_id)
            .join(User, User.id == UserClub.user_id)
            .where(
                UserClub.club_id == club_id,
                UserClub.role == Role.ADMIN.value,
                User.deleted_at.is_(None),
                User.is_active.is_(True),
            )
            .order_by(UserClub.user_id)
        )
    )


def told(session: Session, club_id: str) -> list[str]:
    """The administrators the in-app notice reaches: none while the module is switched
    off for the club; not those who switched notifications in the application off."""
    if not enabled_for(session, club_id, {}):
        return []
    channel = (Channel.IN_APP.value, "")
    return [u for u in admins(session, club_id) if channel in user_channels(pref_of(session, u))]


def reach(session: Session, club_id: str) -> int:
    """``trash.notice``: how many administrators the notice reaches now. Core counts the
    notice as given only when this is above 0."""
    return len(told(session, club_id))


def on_purge_soon(session: Session, evt: TrashPurgeSoon) -> int:
    """Queue the in-app notice of ``evt`` for every administrator of its club who
    receives notifications in the application. Nothing while the module is switched off
    for the club. Commits; returns the number of notices queued."""
    if not evt.count:
        return 0
    rendered = render(KIND, count=evt.count, days=evt.days, purge_on=evt.purge_on)
    channel = Channel.IN_APP.value
    n = 0
    for user_id in told(session, evt.club_id):
        recipient = Recipient(channel, user_id, user_id=user_id, role=Role.ADMIN)
        if queue(
            session,
            club_id=evt.club_id,
            kind=KIND,
            recipient=recipient,
            rendered=rendered,
            key=dedup_key(KIND, evt.club_id, evt.purge_on, channel, user_id),
            path=PAGE,
        ):
            n += 1
    session.commit()
    return n
