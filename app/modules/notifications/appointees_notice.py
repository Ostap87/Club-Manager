"""The in-app notice "a coach's helpers stay without him" (roles.md §9.1).

Core publishes ``AppointerLeft`` when a coach who appointed people is switched off,
deleted, demoted by an administrator or taken out of the club by his own coach: the
people he appointed stay active with their rights, and every administrator of the club
is told in the application (the bell and the page "Сповіщення"), with the list of those
people and a link to the users page, to review them.

As the other administrators' notices (:mod:`.trash_notice`): nothing while the module
is switched off for the club, only to those who receive notifications in the
application, an administrators' kind (``ADMIN_KINDS``) and one notice per administrator
and event. The super-administrator is nobody else's to see (roles.md §10.7.3): he is
never named to another administrator, neither as the coach nor among the helpers.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import Role, User
from app.core.rbac.appoint import AppointerLeft
from app.modules.notifications.delivery import Recipient, dedup_key, queue
from app.modules.notifications.messages import render
from app.modules.notifications.models import Channel
from app.modules.notifications.rules import APPOINTER_LEFT
from app.modules.notifications.trash_notice import told

KIND = APPOINTER_LEFT
PAGE = "/admin/users"


def on_appointer_left(session: Session, evt: AppointerLeft) -> int:
    """Queue the in-app notice of ``evt`` for every administrator of its club who
    receives notifications in the application. Commits; returns the number queued."""
    coach = session.get(User, evt.user_id)
    if coach is None or not evt.helper_ids:
        return 0
    found = {u.id: u for u in session.scalars(select(User).where(User.id.in_(evt.helper_ids)))}
    helpers = [found[i] for i in evt.helper_ids if i in found and found[i].deleted_at is None]
    channel = Channel.IN_APP.value
    n = 0
    for user_id in told(session, evt.club_id):
        reader = session.get(User, user_id)
        sees_all = reader is not None and reader.is_superadmin
        if coach.is_superadmin and not sees_all:
            continue
        names = [h.display_name for h in helpers if sees_all or not h.is_superadmin]
        if not names:
            continue
        rendered = render(KIND, coach=coach.display_name, reason=evt.reason, names=", ".join(names))
        recipient = Recipient(channel, user_id, user_id=user_id, role=Role.ADMIN)
        key = dedup_key(
            KIND,
            evt.club_id,
            evt.user_id,
            evt.reason,
            evt.occurred_at.isoformat(),
            channel,
            user_id,
        )
        if queue(
            session,
            club_id=evt.club_id,
            kind=KIND,
            recipient=recipient,
            rendered=rendered,
            key=key,
            path=PAGE,
        ):
            n += 1
    session.commit()
    return n


def subscribe() -> None:
    """Called once at start-up (the module's ``on_startup``)."""
    from app.core.db import get_db
    from app.core.events.bus import bus

    def _handle(evt: AppointerLeft) -> None:
        with get_db().session() as session:
            on_appointer_left(session, evt)

    bus.subscribe(AppointerLeft, _handle)
