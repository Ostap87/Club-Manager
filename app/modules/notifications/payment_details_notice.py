"""The in-app notice "the payment details were changed".

The membership module publishes ``PaymentDetailsChanged`` when somebody who has the right changes
where people pay the club. Money goes there, so every administrator of the club but the
author is told in the application: who did it, for which club, and a link to the page.
The values are not in the notice: the page and the change log have them.

As the other administrators' notices (:mod:`.trash_notice`): nothing while the module is
switched off for the club, only to those who receive notifications in the application, an
administrators' kind (``ADMIN_KINDS``) and one notice per administrator and change. The
super-administrator is nobody else's to see (roles.md §10.7.3): what he changed is told
without a name. Only who may open the page is sent to it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from app.core.models import Role, User
from app.core.rbac.admin_rights import own_levels
from app.core.rbac.permissions import Level
from app.modules.athletes.models import MemberClub
from app.modules.notifications.delivery import Recipient, dedup_key, queue
from app.modules.notifications.messages import render
from app.modules.notifications.models import Channel
from app.modules.notifications.rules import PAYMENT_DETAILS
from app.modules.notifications.trash_notice import told

if TYPE_CHECKING:  # the membership module is imported only while it is installed
    from app.modules.membership.events import PaymentDetailsChanged

KIND = PAYMENT_DETAILS
RIGHT = "admin.payment_details"
PAGE = "/admin/payment-details"


def on_payment_details(session: Session, evt: PaymentDetailsChanged) -> int:
    """Queue the in-app notice of ``evt`` for every administrator of its club but the one who
    made the change. Commits; returns the number queued."""
    author = session.get(User, evt.actor_id) if evt.actor_id else None
    club = session.get(MemberClub, evt.member_club_id) if evt.member_club_id else None
    channel = Channel.IN_APP.value
    there = evt.member_club_id and evt.reason != "club_deleted"
    page = f"{PAGE}?club={evt.member_club_id}" if there else PAGE
    n = 0
    for user_id in told(session, evt.club_id):
        if user_id == evt.actor_id:
            continue
        reader = session.get(User, user_id)
        sees_all = reader is not None and reader.is_superadmin
        opens = sees_all or (
            own_levels(session, evt.club_id, user_id).get(RIGHT, Level.NONE) == Level.WRITE
        )
        named = author is not None and (sees_all or not author.is_superadmin)
        rendered = render(
            KIND,
            author=author.display_name if author is not None and named else "",
            club=club.name if club is not None and club.club_id == evt.club_id else "",
            reason=evt.reason,
            opens=opens,
        )
        if queue(
            session,
            club_id=evt.club_id,
            kind=KIND,
            recipient=Recipient(channel, user_id, user_id=user_id, role=Role.ADMIN),
            rendered=rendered,
            key=dedup_key(KIND, evt.details_id, evt.occurred_at.isoformat(), channel, user_id),
            path=page if opens else None,
        ):
            n += 1
    session.commit()
    return n


def subscribe() -> None:
    """Called once at start-up (the module's ``on_startup``), while membership is installed."""
    from app.core.db import get_db
    from app.core.events.bus import bus
    from app.core.modules.registry import registry

    if "membership" not in registry:
        return
    from app.modules.membership.events import PaymentDetailsChanged

    def _handle(evt: PaymentDetailsChanged) -> None:
        with get_db().session() as session:
            on_payment_details(session, evt)

    bus.subscribe(PaymentDetailsChanged, _handle)
