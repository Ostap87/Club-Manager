"""The in-app notice "a coach wrote to the administrator".

The admin_contact module publishes ``AdminContactReceived`` when a coach leaves a message
for the administrator of the installation. This module tells every super-administrator in
the application (the bell and the page "Сповіщення"), with a link to the inbox
«Повідомлення від тренерів». Nobody else is told: not the club's administrators, not the
coach.

The notice is written straight into the super-administrator's in-app list and never goes
through the delivery queue: a delivery is logged under the club, and the club's
administrators read that log (who was told, what the notice says). It is written in the
coach's club and in every club the super-administrator is a member of, so the bell shows
it in the club he works in. Nothing in a club where this module is switched off, and
nothing for a super-administrator who switched notifications in the application off; the
message itself stays in the inbox either way. Like the other "you need to act" notices,
it ignores the notice types a person chose: only the in-app on/off switch counts. The
link points at the message in the inbox, and a notice of the same message for the same
person and club is written once, however many times the event is handled.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import Club, User, UserClub
from app.modules.notifications.delivery import enabled_for, pref_of, user_channels
from app.modules.notifications.messages import render
from app.modules.notifications.models import Channel, Notification
from app.modules.notifications.rules import ADMIN_CONTACT

if TYPE_CHECKING:  # the admin_contact module is imported only while it is installed
    from app.modules.admin_contact.events import AdminContactReceived

KIND = ADMIN_CONTACT


def superadmins(session: Session) -> list[User]:
    return list(
        session.scalars(
            select(User)
            .where(
                User.is_superadmin.is_(True),
                User.is_active.is_(True),
                User.deleted_at.is_(None),
            )
            .order_by(User.id)
        )
    )


def _clubs(session: Session, evt_club_id: str, user_id: str) -> list[str]:
    """The coach's club first, then the clubs the super-administrator is a member of."""
    mine = session.scalars(
        select(UserClub.club_id).where(UserClub.user_id == user_id).order_by(UserClub.club_id)
    )
    return list(dict.fromkeys([evt_club_id, *mine]))


def on_admin_contact(session: Session, evt: AdminContactReceived) -> int:
    """Write the in-app notice of ``evt`` for every super-administrator who receives
    notifications in the application. Commits; returns the number written."""
    from app.modules.admin_contact.models import AdminContactMessage

    message = session.get(AdminContactMessage, evt.message_id)
    club = session.get(Club, evt.club_id)
    if message is None or club is None or message.club_id != evt.club_id:
        return 0
    rendered = render(KIND, author=message.author_name, club=club.name, subject=message.subject)
    link = link_for(message.id)
    in_app = (Channel.IN_APP.value, "")
    enabled: dict[str, bool] = {}
    n = 0
    for user in superadmins(session):
        if in_app not in user_channels(pref_of(session, user.id)):
            continue
        for club_id in _clubs(session, evt.club_id, user.id):
            if not enabled_for(session, club_id, enabled):
                continue
            if _told(session, user.id, club_id, link):
                continue
            session.add(
                Notification(
                    club_id=club_id,
                    user_id=user.id,
                    kind=KIND,
                    title=rendered.title,
                    body=rendered.body,
                    link=link,
                )
            )
            n += 1
    session.commit()
    return n


def link_for(message_id: str) -> str:
    """The inbox, at the message: also what tells one message's notice from another's."""
    from app.modules.admin_contact.service import INBOX_PATH

    return f"{INBOX_PATH}#m-{message_id}"


def _told(session: Session, user_id: str, club_id: str, link: str) -> bool:
    """A notice of this message already written (the event handled twice)."""
    return (
        session.scalar(
            select(Notification.id).where(
                Notification.kind == KIND,
                Notification.user_id == user_id,
                Notification.club_id == club_id,
                Notification.link == link,
            )
        )
        is not None
    )


def subscribe() -> None:
    """Called at start-up (the module's ``on_startup``, after the bus is cleared), while
    admin_contact is installed. Handling one event twice still writes one notice."""
    from app.core.db import get_db
    from app.core.events.bus import bus
    from app.core.modules.registry import registry

    if "admin_contact" not in registry:
        return
    from app.modules.admin_contact.events import AdminContactReceived

    def _handle(evt: AdminContactReceived) -> None:
        with get_db().session() as session:
            on_admin_contact(session, evt)

    bus.subscribe(AdminContactReceived, _handle)
