"""The poll as a kind of broadcast (extension point ``broadcast.message_type``): the block
of the first step, its check, what is added to the text and the link to answer by."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from app.core.clock import club_timezone
from app.core.config import get_settings
from app.core.context import ClubContext
from app.core.db import utcnow
from app.core.i18n import get_translator
from app.modules.broadcast.message_types import MessageType
from app.modules.broadcast.models import Broadcast, BroadcastRecipient, BroadcastStatus
from app.modules.notifications.cabinet import quiet_until
from app.modules.notifications.models import Channel
from app.modules.notifications.settings import get_notify_settings
from app.modules.polls.domain import MIN_OPEN, PollSpec, clean
from app.modules.polls.service import of_broadcast, start
from app.modules.polls.voting import aware, is_open

KEY = "poll"
# Telegram takes 4096 characters with the title; the rest is for the names put in.
TEXT_MAX = 3900


def _clean(session: Session, ctx: ClubContext, raw: Mapping[str, Any]) -> dict[str, Any]:
    zone = club_timezone(session, ctx.club_id)
    t = get_translator(get_settings().default_locale)
    return clean(raw, t, zone=zone, opens=utcnow()).payload(zone)


def _check(session: Session, ctx: ClubContext, b: Broadcast) -> dict[str, str]:
    """Asked on the last step, when the time of sending is known, when a planned broadcast
    is due, and before a broadcast is sent again."""
    poll, now = of_broadcast(session, b.club_id, b.id), utcnow()
    if poll is not None and not is_open(poll):
        return {"closes_at": "polls.error.closed"}
    closes = PollSpec.from_payload(b.payload).closes_at
    if closes <= now:
        return {"closes_at": "polls.error.closes_passed"}
    opens = aware(b.scheduled_at) if b.scheduled_at else now
    if b.status == BroadcastStatus.SCHEDULED.value and opens <= now:
        return {}  # it is due and there is still time to answer
    opens = max(opens, now)
    if closes < opens + MIN_OPEN:
        return {"closes_at": "polls.error.closes_soon"}
    outside = set(b.channels) - {Channel.IN_APP.value}
    s = get_notify_settings()
    zone = club_timezone(session, b.club_id).key
    loud = quiet_until(opens, zone, s.quiet_from, s.quiet_until) if outside else None
    if loud is not None and closes < loud + MIN_OPEN:
        return {"closes_at": "polls.error.closes_quiet"}
    if (
        Channel.TELEGRAM.value in b.channels
        and len(b.title) + len(_body(session, b, None, b.text)) > TEXT_MAX
    ):
        return {"text": "polls.error.text_long"}
    return {}


def _expired(session: Session, b: Broadcast) -> bool:
    """Nobody is invited to answer a poll that takes no answers any more."""
    poll = of_broadcast(session, b.club_id, b.id)
    if poll is not None:
        session.refresh(poll)  # closed by hand while the queue was at work
        return not is_open(poll)
    return PollSpec.from_payload(b.payload).closes_at <= utcnow()


def _body(session: Session, b: Broadcast, r: BroadcastRecipient | None, text: str) -> str:
    t = get_translator(get_settings().default_locale)
    spec = PollSpec.from_payload(b.payload)
    until = spec.closes_at.astimezone(club_timezone(session, b.club_id))
    if r is not None and r.user_id is None:
        how = "polls.message.contact_cabinet" if spec.cabinet_only else "polls.message.contact"
    else:
        how = "polls.message.cabinet" if spec.cabinet_only else "polls.message.account"
    lines = [
        t.gettext("polls.message.question", question=spec.question),
        t.gettext("polls.message.options", options="; ".join(spec.options)),
    ]
    if spec.multiple:
        lines.append(t.gettext("polls.message.multiple"))
    if spec.anonymous:
        lines.append(t.gettext("polls.message.anonymous"))
    lines.append(t.gettext(how, until=f"{until:%d.%m.%Y %H:%M}"))
    return "\n\n".join([text, "\n".join(lines)])


def _link(session: Session, b: Broadcast, r: BroadcastRecipient) -> str | None:
    """Asked for every recipient when the broadcast goes out: the poll is made here."""
    start(session, b, r.athlete_ids)
    return f"/my/polls?a={r.athlete_ids[0]}" if r.user_id and r.athlete_ids else None


def _result_url(session: Session, b: Broadcast) -> str | None:
    poll = of_broadcast(session, b.club_id, b.id)
    return f"/polls/{poll.id}" if poll is not None else None


MESSAGE_TYPES = [
    MessageType(
        KEY,
        "polls.type",
        form_template="polls/_form.html",
        clean=_clean,
        body=_body,
        link=_link,
        check=_check,
        expired=_expired,
        result_url=_result_url,
    )
]
