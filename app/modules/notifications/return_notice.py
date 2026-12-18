"""The in-app notice "an athlete came back to a full group".

The groups module publishes ``ReturnQueued`` when an athlete who comes back (restored,
back from «Вибув», in the member club of the group again) would take a group over its
limit: the athlete is put at the end of the group's queue instead. This module tells
every administrator of the club in the application (the bell and the page
"Сповіщення"), with a link to the group's queue.

As the notice before the automatic removal (:mod:`.trash_notice`): nothing while the
module is switched off for the club, only to those who receive notifications in the
application, an administrators' kind (``ADMIN_KINDS``: the role is asked again right
before sending), and one notice per administrator and event.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from app.core.models import Role
from app.modules.athletes.models import Athlete
from app.modules.notifications.delivery import Recipient, dedup_key, queue
from app.modules.notifications.messages import render
from app.modules.notifications.models import Channel
from app.modules.notifications.rules import RETURN_QUEUED
from app.modules.notifications.trash_notice import told

if TYPE_CHECKING:  # the groups module is optional: imported only while it is installed
    from app.modules.groups.waitlist import ReturnQueued

KIND = RETURN_QUEUED


def group_path(group_id: str) -> str:
    """The group's page, at its queue."""
    return f"/schedule/groups/{group_id}#waitlist"


def on_return_queued(session: Session, evt: ReturnQueued) -> int:
    """Queue the in-app notice of ``evt`` for every administrator of its club who
    receives notifications in the application. Commits; returns the number queued."""
    from app.modules.groups.models import TrainingGroup

    group = session.get(TrainingGroup, evt.group_id)
    athlete = session.get(Athlete, evt.athlete_id)
    if group is None or athlete is None or group.club_id != evt.club_id:
        return 0
    rendered = render(KIND, athlete=athlete.full_name, group=group.name, position=evt.position)
    channel = Channel.IN_APP.value
    n = 0
    for user_id in told(session, evt.club_id):
        recipient = Recipient(channel, user_id, user_id=user_id, role=Role.ADMIN)
        key = dedup_key(
            KIND,
            evt.club_id,
            evt.group_id,
            evt.athlete_id,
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
            path=group_path(evt.group_id),
        ):
            n += 1
    session.commit()
    return n
